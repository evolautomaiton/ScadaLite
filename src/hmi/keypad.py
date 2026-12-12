"""Tastierino numerico a schermo per pannelli touch.

Si apre sopra l'oggetto che lo chiama, con tasti grandi: cifre, virgola, segno, cancella, C,
Annulla e OK. Accetta anche la tastiera fisica (cifre, , . - Backspace Canc Invio Esc).
La validazione la fa chi lo apre (`validate(testo)` → messaggio d'errore o None): finché il
valore non è valido OK non chiude e il messaggio resta visibile sotto il display.
"""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QGuiApplication, QKeyEvent
from PySide6.QtWidgets import QDialog, QGridLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

KEY = 64            # lato dei tasti [px]
MAX_LEN = 24

_STYLE = """
QDialog { background:#232a31; border:2px solid #56606b; border-radius:8px; }
QLabel { background:transparent; border:none; }
QLabel#title { color:#8a949e; font-size:14px; }
QLabel#display { background:#0f1418; color:#e6e6e6; border:1px solid #56606b; border-radius:4px;
                 padding:4px 10px; font-size:30px; font-weight:bold; font-family:monospace; }
QLabel#display[error="true"] { border:2px solid #e74c3c; }
QLabel#hint { color:#8a949e; font-size:13px; }
QLabel#error { color:#ff8a80; font-size:13px; }
QPushButton { background:#3b4450; color:#ffffff; border:1px solid #56606b; border-radius:6px; font-size:24px; }
QPushButton:pressed { background:#1b4f72; }
QPushButton:disabled { background:#2b3138; color:#5d6670; }
QPushButton#ok { background:#1e8449; font-weight:bold; }
QPushButton#ok:pressed { background:#145a32; }
QPushButton#cancel { background:#5d6d7e; font-size:18px; }
QPushButton#edit { background:#4a525b; font-size:20px; }
"""


class NumericKeypad(QDialog):
    def __init__(self, title: str, text: str = "", *, decimals: bool = True, negative: bool = True,
                 hint: str = "", validate: Callable[[str], str | None] | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setModal(True)
        self.setStyleSheet(_STYLE)
        self.validate = validate or (lambda _t: None)
        self.decimals = decimals
        self.negative = negative
        self.text = text.strip()
        self._fresh = True          # il primo tasto sostituisce il valore mostrato

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(6)
        caption = QLabel(title, self)
        caption.setObjectName("title")
        layout.addWidget(caption)
        self.display = QLabel(self)
        self.display.setObjectName("display")
        self.display.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.display.setMinimumHeight(54)
        layout.addWidget(self.display)
        if hint:
            hint_label = QLabel(hint, self)
            hint_label.setObjectName("hint")
            layout.addWidget(hint_label)
        self.error_label = QLabel("", self)
        self.error_label.setObjectName("error")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        layout.addWidget(self.error_label)

        grid = QGridLayout()
        grid.setSpacing(6)
        self.buttons: dict[str, QPushButton] = {}
        rows = (("7", "8", "9", "⌫"), ("4", "5", "6", "C"), ("1", "2", "3", "±"), (",", "0"))
        for r, row in enumerate(rows):
            for c, key in enumerate(row):
                grid.addWidget(self._key(key), r, c)
        self.buttons[","].setEnabled(decimals)
        self.buttons["±"].setEnabled(negative)
        cancel = self._key("Annulla", "cancel")
        ok = self._key("OK", "ok")
        grid.addWidget(ok, 3, 2, 1, 2)
        grid.addWidget(cancel, 4, 0, 1, 4)
        cancel.setMinimumHeight(KEY * 3 // 4)
        layout.addLayout(grid)
        self._refresh()

    def _key(self, key: str, name: str = "") -> QPushButton:
        button = QPushButton(key, self)
        button.setObjectName(name or ("edit" if key in ("⌫", "C", "±") else ""))
        button.setMinimumSize(KEY, KEY)
        button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setAutoDefault(False)
        button.clicked.connect(lambda _=False, k=key: self.press(k))
        self.buttons[key] = button
        return button

    # ---- tasti ----
    def press(self, key: str) -> None:
        if key == "OK":
            self.confirm()
            return
        if key == "Annulla":
            self.reject()
            return
        text = "" if self._fresh and key not in ("⌫", "±") else self.text
        self._fresh = False
        if key == "⌫":
            text = text[:-1]
        elif key == "C":
            text = ""
        elif key == "±":
            if self.negative:
                text = text[1:] if text.startswith("-") else "-" + text
        elif key in (",", "."):
            if self.decimals and "," not in text and "." not in text:
                text = (text if text not in ("", "-") else text + "0") + ","
        elif key.isdigit():
            body = text.lstrip("-")
            if body == "0":                     # niente zeri iniziali
                text = text[:-1]
            text += key
        if len(text) <= MAX_LEN:
            self.text = text
        self._refresh()

    def confirm(self) -> bool:
        error = self.validate(self.text)
        if error:
            self._show_error(error)
            return False
        self.accept()
        return True

    def _show_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.setVisible(bool(message))
        self.display.setProperty("error", "true" if message else "false")
        self.display.style().unpolish(self.display)
        self.display.style().polish(self.display)

    def _refresh(self) -> None:
        self.display.setText(self.text or " ")
        # testo selezionato (sarà sostituito): colore più tenue
        self.display.setStyleSheet("color:#8a949e;" if self._fresh and self.text else "")
        self._show_error("")

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key, text = event.key(), event.text()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.confirm()
        elif key == Qt.Key.Key_Escape:
            self.reject()
        elif key == Qt.Key.Key_Backspace:
            self.press("⌫")
        elif key == Qt.Key.Key_Delete:
            self.press("C")
        elif text and (text.isdigit() or text in ",."):
            self.press(text)
        elif text == "-":
            self.press("±")
        else:
            super().keyPressEvent(event)

    # ---- posizione ----
    def place_near(self, widget: QWidget) -> None:
        """Sotto l'oggetto (o sopra, se sotto non c'è spazio), sempre dentro lo schermo."""
        self.adjustSize()
        size = self.sizeHint().expandedTo(self.minimumSizeHint())
        top_left = widget.mapToGlobal(QPoint(0, 0))
        anchor = QRect(top_left, widget.size())
        screen = QGuiApplication.screenAt(anchor.center()) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
        x = anchor.left()
        y = anchor.bottom() + 6
        if y + size.height() > area.bottom():
            y = anchor.top() - size.height() - 6
        x = max(area.left(), min(x, area.right() - size.width()))
        y = max(area.top(), min(y, area.bottom() - size.height()))
        self.move(x, y)

