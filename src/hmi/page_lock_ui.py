"""Schermata di sblocco delle pagine protette, con tastierino per i pannelli touch."""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

STYLE = (
    "QWidget#lock { background:#161b20; }"
    "QLabel { color:#e6e6e6; background:transparent; }"
    "QLabel#lock_title { font-size:20px; font-weight:bold; }"
    "QLabel#lock_error { color:#e74c3c; }"
    "QLineEdit { background:#0f1317; color:#ffffff; border:1px solid #3b4450; border-radius:4px;"
    " padding:6px; font-size:20px; }"
    "QPushButton { background:#2c343d; color:#e6e6e6; border:1px solid #3b4450; border-radius:6px; font-size:18px; }"
    "QPushButton:pressed { background:#3b4450; }"
    "QPushButton#lock_ok { background:#2e7d32; border-color:#2e7d32; font-weight:bold; }"
    "QPushButton#lock_ok:disabled { background:#2c343d; color:#6c757d; }"
)
KEY = 58


class LockScreen(QWidget):
    """Titolo, campo password (tastiera fisica o tastierino a schermo), pulsante Sblocca."""

    unlock_requested = Signal(str)

    def __init__(self, title: str = "", parent: QWidget | None = None, *, cancel: Callable[[], None] | None = None,
                 hint: str = "Inserire la password per aprire la pagina") -> None:
        super().__init__(parent)
        self.setObjectName("lock")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(STYLE)
        outer = QVBoxLayout(self)
        outer.addStretch(1)
        box = QVBoxLayout()
        box.setSpacing(10)
        self.title_label = QLabel()
        self.title_label.setObjectName("lock_title")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box.addWidget(self.title_label)
        hint = QLabel(hint)
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box.addWidget(hint)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.password.setFixedWidth(KEY * 3 + 20)
        self.password.returnPressed.connect(self.submit)
        self.password.textChanged.connect(self._changed)
        box.addWidget(self.password, 0, Qt.AlignmentFlag.AlignHCenter)
        grid = QGridLayout()
        grid.setSpacing(8)
        keys = ["7", "8", "9", "4", "5", "6", "1", "2", "3", "C", "0", "⌫"]
        for i, key in enumerate(keys):
            button = QPushButton(key)
            button.setFixedSize(KEY, KEY)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.clicked.connect(lambda _c=False, k=key: self.press(k))
            grid.addWidget(button, i // 3, i % 3)
        pad = QWidget()
        pad.setLayout(grid)
        box.addWidget(pad, 0, Qt.AlignmentFlag.AlignHCenter)
        row = QHBoxLayout()
        if cancel is not None:
            back = QPushButton("Annulla")
            back.setFixedHeight(KEY)
            back.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            back.clicked.connect(cancel)
            row.addWidget(back)
        self.ok = QPushButton("Sblocca")
        self.ok.setObjectName("lock_ok")
        self.ok.setFixedHeight(KEY)
        self.ok.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.ok.clicked.connect(self.submit)
        row.addWidget(self.ok)
        holder = QWidget()
        holder.setLayout(row)
        holder.setFixedWidth(KEY * 3 + 16)
        box.addWidget(holder, 0, Qt.AlignmentFlag.AlignHCenter)
        self.error = QLabel()
        self.error.setObjectName("lock_error")
        self.error.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box.addWidget(self.error)
        outer.addLayout(box)
        outer.addStretch(1)
        self.set_title(title)
        self._changed()

    def set_title(self, title: str) -> None:
        self.title_label.setText(f"🔒  {title}" if title else "🔒")

    def press(self, key: str) -> None:
        if key == "C":
            self.password.clear()
        elif key == "⌫":
            self.password.backspace()
        else:
            self.password.insert(key)
        self.password.setFocus()

    def _changed(self) -> None:
        self.ok.setEnabled(bool(self.password.text()))
        if self.password.text():
            self.error.clear()

    def submit(self) -> None:
        if self.password.text():
            self.unlock_requested.emit(self.password.text())

    def reset(self) -> None:
        self.password.clear()
        self.error.clear()

    def show_error(self, message: str) -> None:
        self.password.clear()
        self.error.setText(message)
        self.password.setFocus()

    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().showEvent(event)
        self.password.setFocus()


class PasswordDialog(QDialog):
    """Richiesta della password in una finestra (pop-up protette, modalità modifica).
    `check(password)` restituisce "" se va bene, altrimenti il messaggio d'errore."""

    def __init__(self, title: str, check: Callable[[str], str], parent: QWidget | None = None, *,
                 hint: str = "Inserire la password per aprire la pagina") -> None:
        super().__init__(parent)
        self.setWindowTitle("Password richiesta")
        self.check = check
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.screen = LockScreen(title, self, cancel=self.reject, hint=hint)
        self.screen.unlock_requested.connect(self._try)
        layout.addWidget(self.screen)
        self.resize(360, 520)

    def _try(self, password: str) -> None:
        message = self.check(password)
        if message:
            self.screen.show_error(message)
        else:
            self.accept()
