"""Finestra «Gestione remota»: utenti remoti, avvio/arresto del servizio, registro delle attività.

Si apre dall'HMI (Modifica → Gestione remota…) o da sola:
    python -m web_remote gestione [-c config/plant.yaml]      (oppure scada-remote-gui)
"""

from __future__ import annotations

import io
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont, QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from scada_core.config import ConfigFile
from scada_core.errors import ConfigError

from . import control
from .config import RemoteConfig
from .security import ROLE_LABELS, ROLES, RemoteUser, UserStore, password_problem, totp_uri

OK_COLOR, STOP_COLOR, WARN_COLOR = "#2ecc40", "#8a949e", "#e67e22"
EVENT_LABELS = {
    "login": "accesso", "login_failed": "accesso fallito", "login_locked": "accesso bloccato", "lockout": "blocco",
    "logout": "uscita", "connect": "collegato", "disconnect": "scollegato", "write": "scrittura",
    "write_failed": "scrittura non riuscita", "macro": "macro", "popup": "pop-up", "command_refused": "comando rifiutato",
    "ip_denied": "rete non ammessa", "service_start": "servizio avviato", "service_stop": "servizio fermato",
}


def qr_pixmap(text: str, scale: int = 7) -> QPixmap | None:
    try:
        import segno
    except ImportError:
        return None
    buffer = io.BytesIO()
    segno.make(text, error="m").save(buffer, kind="png", scale=scale, border=3)
    pixmap = QPixmap()
    pixmap.loadFromData(buffer.getvalue(), "PNG")
    return pixmap


class _Result(QObject):
    """Riporta nel thread dell'interfaccia il risultato di un'operazione lenta."""

    done = Signal(object)


def run_in_background(func: Callable[[], Any], on_done: Callable[[Any], None], owner: QObject) -> None:
    relay = _Result(owner)
    relay.done.connect(on_done)
    relay.done.connect(relay.deleteLater)

    def work() -> None:
        try:
            result = func()
        except Exception as exc:  # noqa: BLE001 - mostrato all'utente
            result = (False, str(exc))
        relay.done.emit(result)

    threading.Thread(target=work, name="gestione-remota", daemon=True).start()


# ---- dialoghi degli utenti -----------------------------------------------------------------------
class PasswordFields(QWidget):
    """Password ripetuta due volte con il controllo dei requisiti mentre si scrive."""

    changed = Signal()

    def __init__(self, username: Callable[[], str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.username = username
        layout = QFormLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.first = QLineEdit(self)
        self.first.setEchoMode(QLineEdit.EchoMode.Password)
        self.second = QLineEdit(self)
        self.second.setEchoMode(QLineEdit.EchoMode.Password)
        self.show_box = QCheckBox("Mostra", self)
        self.show_box.toggled.connect(self._toggle)
        row = QHBoxLayout()
        row.addWidget(self.first, 1)
        row.addWidget(self.show_box)
        layout.addRow("Password", row)
        layout.addRow("Ripeti", self.second)
        self.hint = QLabel(self)
        self.hint.setWordWrap(True)
        layout.addRow("", self.hint)
        for field in (self.first, self.second):
            field.textChanged.connect(self._check)
        self._check()

    def _toggle(self, visible: bool) -> None:
        mode = QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password
        self.first.setEchoMode(mode)
        self.second.setEchoMode(mode)

    def problem(self) -> str:
        password = self.first.text()
        problem = password_problem(password, self.username())
        if not problem and self.second.text() != password:
            problem = "le due password non coincidono"
        return problem

    def _check(self) -> None:
        problem = self.problem()
        if not self.first.text():
            self.hint.setText("Almeno 12 caratteri, senza il nome utente.")
            self.hint.setStyleSheet(f"color:{STOP_COLOR};")
        else:
            self.hint.setText("Password valida" if not problem else problem[0].upper() + problem[1:])
            self.hint.setStyleSheet(f"color:{OK_COLOR if not problem else WARN_COLOR};")
        self.changed.emit()

    @property
    def password(self) -> str:
        return self.first.text()


class AddUserDialog(QDialog):
    def __init__(self, store: UserStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Nuovo utente remoto")
        self.store = store
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit(self)
        self.name.setPlaceholderText("es. mario.rossi")
        self.name.setMaxLength(64)
        self.role = QComboBox(self)
        for role in ROLES:
            self.role.addItem(f"{role} — {ROLE_LABELS[role]}", role)
        form.addRow("Nome utente", self.name)
        form.addRow("Ruolo", self.role)
        layout.addLayout(form)
        self.passwords = PasswordFields(lambda: self.name.text().strip(), self)
        layout.addWidget(self.passwords)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Crea utente")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Annulla")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.name.textChanged.connect(self.passwords._check)
        self.passwords.changed.connect(self._update)
        self.user: RemoteUser | None = None
        self._update()

    def _update(self) -> None:
        name = self.name.text().strip()
        ok = bool(name) and self.store.get(name) is None and not self.passwords.problem()
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(ok)
        self.name.setToolTip("utente già esistente" if name and self.store.get(name) else "")

    def accept(self) -> None:
        try:
            self.user = self.store.add(self.name.text().strip(), self.passwords.password, self.role.currentData())
        except ValueError as exc:
            QMessageBox.warning(self, "Utente non creato", str(exc))
            return
        super().accept()


class PasswordDialog(QDialog):
    def __init__(self, username: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Nuova password per {username}")
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"Nuova password per <b>{username}</b>. Le sue sessioni aperte si chiuderanno.", self))
        self.passwords = PasswordFields(lambda: username, self)
        layout.addWidget(self.passwords)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Cambia password")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Annulla")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.passwords.changed.connect(lambda: self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(not self.passwords.problem()))
        self.passwords.changed.emit()


class QrDialog(QDialog):
    """Codice QR del TOTP da inquadrare con l'app di autenticazione."""

    def __init__(self, user: RemoteUser, parent: QWidget | None = None, *, new: bool = True) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Codice per l'app di autenticazione — {user.name}")
        layout = QVBoxLayout(self)
        intro = QLabel(
            f"{'Utente creato. ' if new else ''}Fai inquadrare questo codice a <b>{user.name}</b> con l'app di "
            "autenticazione sul telefono (Google o Microsoft Authenticator, FreeOTP, Aegis…):<br>"
            "nell'app premere <b>+</b> → <b>Scansiona codice QR</b>.", self)
        intro.setWordWrap(True)
        layout.addWidget(intro)
        image = QLabel(self)
        image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pixmap = qr_pixmap(totp_uri(user.name, user.totp_secret))
        if pixmap is not None:
            image.setPixmap(pixmap)
            image.setStyleSheet("background:white; padding:6px;")
        else:
            image.setText("(codice QR non disponibile: libreria segno non installata)")
        layout.addWidget(image)
        grouped = " ".join(user.totp_secret[i:i + 4] for i in range(0, len(user.totp_secret), 4))
        manual = QLabel(f"Oppure inserire a mano la chiave (tipo: <b>basato sul tempo</b>):<br><b>{grouped}</b>", self)
        manual.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        manual.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(manual)
        warning = QLabel("Il codice dà accesso all'impianto insieme alla password: non fotografarlo né inviarlo per e-mail. "
                         "Chiudendo questa finestra non sarà più visibile (se serve, si genera un nuovo QR).", self)
        warning.setWordWrap(True)
        warning.setStyleSheet(f"color:{WARN_COLOR};")
        layout.addWidget(warning)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("Chiudi")
        copy = buttons.addButton("Copia chiave", QDialogButtonBox.ButtonRole.ActionRole)
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(user.totp_secret))
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)


# ---- finestra principale ---------------------------------------------------------------------------
class RemoteManagerDialog(QDialog):
    def __init__(self, config: ConfigFile, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Gestione remota")
        self.resize(820, 600)
        self.config = config
        self.remote = RemoteConfig.from_config(config)
        self.store = UserStore(self.remote.users_file)
        self.busy = False
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget(self)
        self.tabs.addTab(self._build_service_tab(), "Servizio")
        self.tabs.addTab(self._build_users_tab(), "Utenti")
        self.tabs.addTab(self._build_audit_tab(), "Registro attività")
        layout.addWidget(self.tabs)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        close.button(QDialogButtonBox.StandardButton.Close).setText("Chiudi")
        close.rejected.connect(self.reject)
        layout.addWidget(close)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh_status)
        self.timer.start(2000)
        self.tabs.currentChanged.connect(lambda i: i == 2 and self.refresh_audit())
        self.refresh_users()
        self.refresh_status()

    # ---- servizio ----
    def _build_service_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        state_box = QGroupBox("Stato", page)
        state_layout = QVBoxLayout(state_box)
        self.state_label = QLabel(state_box)
        font = QFont(self.state_label.font())
        font.setPointSize(font.pointSize() + 3)
        font.setBold(True)
        self.state_label.setFont(font)
        state_layout.addWidget(self.state_label)
        self.message_label = QLabel(state_box)
        self.message_label.setWordWrap(True)
        self.message_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        state_layout.addWidget(self.message_label)
        buttons = QHBoxLayout()
        self.start_button = QPushButton("▶  Avvia servizio", state_box)
        self.stop_button = QPushButton("■  Ferma servizio", state_box)
        self.start_button.clicked.connect(self.start_service)
        self.stop_button.clicked.connect(self.stop_service)
        self.mock_box = QCheckBox("Tag simulati (prova senza PLC)", state_box)
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.stop_button)
        buttons.addWidget(self.mock_box)
        buttons.addStretch(1)
        state_layout.addLayout(buttons)
        self.enabled_box = QCheckBox("Accesso remoto abilitato (remote.enabled in plant.yaml)", state_box)
        self.enabled_box.setChecked(self.remote.enabled)
        self.enabled_box.toggled.connect(self.set_enabled)
        state_layout.addWidget(self.enabled_box)
        layout.addWidget(state_box)

        address_box = QGroupBox("Indirizzi", page)
        address_layout = QVBoxLayout(address_box)
        self.urls = QListWidget(address_box)
        self.urls.setMaximumHeight(90)
        self.urls.itemDoubleClicked.connect(lambda item: QDesktopServices.openUrl(QUrl(item.text())))
        address_layout.addWidget(self.urls)
        row = QHBoxLayout()
        open_button = QPushButton("Apri nel browser", address_box)
        open_button.clicked.connect(self.open_browser)
        copy_button = QPushButton("Copia indirizzo", address_box)
        copy_button.clicked.connect(lambda: self.urls.currentItem() and QGuiApplication.clipboard().setText(self.urls.currentItem().text()))
        row.addWidget(open_button)
        row.addWidget(copy_button)
        row.addStretch(1)
        address_layout.addLayout(row)
        for url in control.urls(self.remote):
            self.urls.addItem(url)
        self.urls.setCurrentRow(0)
        layout.addWidget(address_box)

        info_box = QGroupBox("Configurazione", page)
        info = QFormLayout(info_box)
        allow = ", ".join(str(n) for n in self.remote.allow) or "tutte (sconsigliato)"
        info.addRow("Porta", QLabel(str(self.remote.port), info_box))
        allow_label = QLabel(allow, info_box)
        allow_label.setWordWrap(True)
        info.addRow("Reti ammesse", allow_label)
        info.addRow("Uscita per inattività", QLabel(f"{self.remote.idle_minutes:g} minuti", info_box))
        info.addRow("Blocco", QLabel(f"dopo {self.remote.lockout_attempts} tentativi falliti, per {self.remote.lockout_minutes:g} minuti", info_box))
        self.cert_label = QLabel(info_box)
        self.cert_label.setWordWrap(True)
        self.cert_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        info.addRow("Certificato", self.cert_label)
        info.addRow("", QLabel(f"<small>Le altre impostazioni si cambiano in {self.config.path or 'plant.yaml'} (sezione remote).</small>", info_box))
        layout.addWidget(info_box)
        layout.addStretch(1)
        self._update_certificate()
        return page

    def _update_certificate(self) -> None:
        from .__main__ import cert_paths
        from .tls import expires, fingerprint

        cert, _key, self_signed = cert_paths(self.remote)
        if not cert.exists():
            self.cert_label.setText("autofirmato, sarà generato al primo avvio" if self_signed else f"{cert} non trovato")
            return
        try:
            kind = "autofirmato" if self_signed else str(cert)
            self.cert_label.setText(f"{kind}, scade il {expires(cert):%d/%m/%Y}<br><small>SHA-256 {fingerprint(cert)}</small>")
        except Exception as exc:  # noqa: BLE001
            self.cert_label.setText(f"non leggibile: {exc}")

    def refresh_status(self) -> None:
        if self.busy:
            return
        state = control.status(self.config, self.remote)
        color = OK_COLOR if state.running else (WARN_COLOR if not state.ours else STOP_COLOR)
        self.state_label.setText(f"<span style='color:{color}'>●</span> Servizio {state.text}")
        self.start_button.setEnabled(not state.running and state.ours)
        self.stop_button.setEnabled(state.running)
        self.mock_box.setEnabled(not state.running)
        if not self.store.all() and not state.running:
            self.message_label.setText("Nessun utente remoto: crearne almeno uno nella scheda «Utenti» prima di avviare il servizio.")
        elif not self.enabled_box.isChecked() and not state.running:
            self.message_label.setText("L'accesso remoto è disabilitato: spuntare «Accesso remoto abilitato» per poterlo avviare.")
        elif self.message_label.property("sticky") is None:
            self.message_label.setText("")

    def _set_busy(self, text: str) -> None:
        self.busy = True
        self.state_label.setText(f"<span style='color:{WARN_COLOR}'>●</span> {text}")
        self.start_button.setEnabled(False)
        self.stop_button.setEnabled(False)
        QApplication.setOverrideCursor(Qt.CursorShape.BusyCursor)

    def _finished(self, result: tuple[bool, str]) -> None:
        QApplication.restoreOverrideCursor()
        self.busy = False
        ok, message = result
        self.message_label.setProperty("sticky", True)
        self.message_label.setText(message[0].upper() + message[1:] if message else "")
        self.message_label.setStyleSheet("" if ok else f"color:{WARN_COLOR};")
        self._update_certificate()
        self.refresh_status()

    def start_service(self) -> None:
        if not self.store.all():
            QMessageBox.information(self, "Gestione remota", "Crea prima almeno un utente nella scheda «Utenti».")
            self.tabs.setCurrentIndex(1)
            return
        if not self.enabled_box.isChecked():
            answer = QMessageBox.question(self, "Gestione remota", "L'accesso remoto è disabilitato in plant.yaml. Abilitarlo e avviare il servizio?")
            if answer != QMessageBox.StandardButton.Yes:
                return
            self.enabled_box.setChecked(True)
        source = "mock" if self.mock_box.isChecked() else None
        self._set_busy("Avvio in corso…")
        run_in_background(lambda: control.start(self.config, self.remote, source), self._finished, self)

    def stop_service(self) -> None:
        answer = QMessageBox.question(self, "Gestione remota", "Fermare il servizio? Gli utenti collegati verranno scollegati.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._set_busy("Arresto in corso…")
        run_in_background(lambda: control.stop(self.config, self.remote), self._finished, self)

    def set_enabled(self, enabled: bool) -> None:
        if self.config.path is None:
            return
        try:
            control.set_enabled(self.config.path, enabled)
        except OSError as exc:
            QMessageBox.critical(self, "Gestione remota", f"plant.yaml non modificato: {exc}")
            self.enabled_box.blockSignals(True)
            self.enabled_box.setChecked(not enabled)
            self.enabled_box.blockSignals(False)
            return
        self.remote.enabled = enabled
        self.message_label.setProperty("sticky", None)
        self.refresh_status()

    def open_browser(self) -> None:
        item = self.urls.currentItem()
        if item is not None:
            QDesktopServices.openUrl(QUrl(item.text()))

    # ---- utenti ----
    def _build_users_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        self.users_table = QTableWidget(0, 4, page)
        self.users_table.setHorizontalHeaderLabels(["Utente", "Ruolo", "Stato", "Creato il"])
        self.users_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.users_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.users_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.users_table.verticalHeader().setVisible(False)
        self.users_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.users_table.itemSelectionChanged.connect(self._update_user_buttons)
        self.users_table.doubleClicked.connect(lambda _i: self.change_role())
        layout.addWidget(self.users_table)
        row = QHBoxLayout()
        self.add_button = QPushButton("＋ Nuovo utente…", page)
        self.add_button.clicked.connect(self.add_user)
        self.password_button = QPushButton("Nuova password…", page)
        self.password_button.clicked.connect(self.change_password)
        self.qr_button = QPushButton("Nuovo codice QR…", page)
        self.qr_button.clicked.connect(self.new_qr)
        self.role_button = QPushButton("Cambia ruolo", page)
        self.role_button.clicked.connect(self.change_role)
        self.enable_button = QPushButton("Disattiva", page)
        self.enable_button.clicked.connect(self.toggle_enabled)
        self.remove_button = QPushButton("Elimina", page)
        self.remove_button.clicked.connect(self.remove_user)
        for button in (self.add_button, self.password_button, self.qr_button, self.role_button, self.enable_button, self.remove_button):
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)
        note = QLabel("Ogni modifica vale subito: le sessioni aperte dell'utente si chiudono entro pochi secondi. "
                      "«Nuovo codice QR» serve quando l'utente cambia o perde il telefono.", page)
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{STOP_COLOR};")
        layout.addWidget(note)
        return page

    def selected_user(self) -> RemoteUser | None:
        rows = self.users_table.selectionModel().selectedRows()
        if not rows:
            return None
        item = self.users_table.item(rows[0].row(), 0)
        return self.store.get(item.text()) if item else None

    def refresh_users(self, select: str | None = None) -> None:
        current = select or (self.selected_user().name if self.selected_user() else None)
        users = self.store.all()
        self.users_table.setRowCount(len(users))
        for row, user in enumerate(users):
            created = user.created
            try:
                created = datetime.fromisoformat(created).astimezone().strftime("%d/%m/%Y %H:%M") if created else ""
            except (TypeError, ValueError):
                pass
            values = [user.name, ROLE_LABELS[user.role].capitalize() + f" ({user.role})", "attivo" if user.enabled else "disattivato", str(created or "")]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if not user.enabled:
                    item.setForeground(Qt.GlobalColor.gray)
                self.users_table.setItem(row, col, item)
            if user.name == current:
                self.users_table.selectRow(row)
        self._update_user_buttons()

    def _update_user_buttons(self) -> None:
        user = self.selected_user()
        for button in (self.password_button, self.qr_button, self.role_button, self.enable_button, self.remove_button):
            button.setEnabled(user is not None)
        self.enable_button.setText("Riattiva" if user is not None and not user.enabled else "Disattiva")

    def add_user(self) -> None:
        dialog = AddUserDialog(self.store, self)
        if dialog.exec() != QDialog.DialogCode.Accepted or dialog.user is None:
            return
        self.refresh_users(dialog.user.name)
        QrDialog(dialog.user, self).exec()
        self.refresh_status()

    def change_password(self) -> None:
        user = self.selected_user()
        if user is None:
            return
        dialog = PasswordDialog(user.name, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._apply(lambda: self.store.set_password(user.name, dialog.passwords.password), f"Password di {user.name} cambiata.")

    def new_qr(self) -> None:
        user = self.selected_user()
        if user is None:
            return
        answer = QMessageBox.question(self, "Nuovo codice QR",
                                      f"Generare un nuovo codice per {user.name}? Quello registrato nella sua app smetterà di funzionare.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            updated = self.store.reset_totp(user.name)
        except ValueError as exc:
            QMessageBox.warning(self, "Gestione remota", str(exc))
            return
        QrDialog(updated, self, new=False).exec()

    def change_role(self) -> None:
        user = self.selected_user()
        if user is None:
            return
        role = "visualizzatore" if user.role == "operatore" else "operatore"
        answer = QMessageBox.question(self, "Cambia ruolo", f"{user.name}: da {ROLE_LABELS[user.role]} a {ROLE_LABELS[role]}?")
        if answer == QMessageBox.StandardButton.Yes:
            self._apply(lambda: self.store.set_role(user.name, role), f"{user.name}: {ROLE_LABELS[role]}.")

    def toggle_enabled(self) -> None:
        user = self.selected_user()
        if user is not None:
            self._apply(lambda: self.store.set_enabled(user.name, not user.enabled),
                        f"{user.name} {'riattivato' if not user.enabled else 'disattivato'}.")

    def remove_user(self) -> None:
        user = self.selected_user()
        if user is None:
            return
        answer = QMessageBox.question(self, "Elimina utente", f"Eliminare definitivamente l'utente {user.name}?")
        if answer == QMessageBox.StandardButton.Yes:
            self._apply(lambda: self.store.remove(user.name), f"Utente {user.name} eliminato.")

    def _apply(self, change: Callable[[], Any], message: str) -> None:
        try:
            change()
        except ValueError as exc:
            QMessageBox.warning(self, "Gestione remota", str(exc))
            return
        self.refresh_users()
        self.refresh_status()
        self.message_label.setProperty("sticky", True)
        self.message_label.setStyleSheet("")
        self.message_label.setText(message)

    # ---- registro ----
    def _build_audit_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        self.audit_table = QTableWidget(0, 5, page)
        self.audit_table.setHorizontalHeaderLabels(["Data e ora", "Evento", "Utente", "Indirizzo", "Dettagli"])
        self.audit_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.audit_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.audit_table.verticalHeader().setVisible(False)
        header = self.audit_table.horizontalHeader()
        for col in range(4):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(True)
        layout.addWidget(self.audit_table)
        row = QHBoxLayout()
        self.failures_only = QCheckBox("Solo eventi non riusciti", page)
        self.failures_only.toggled.connect(self.refresh_audit)
        refresh = QPushButton("Aggiorna", page)
        refresh.clicked.connect(self.refresh_audit)
        row.addWidget(self.failures_only)
        row.addStretch(1)
        row.addWidget(QLabel(f"<small>{self.remote.audit_file}</small>", page))
        row.addWidget(refresh)
        layout.addLayout(row)
        self.service_log = QPlainTextEdit(page)
        self.service_log.setReadOnly(True)
        self.service_log.setMaximumHeight(110)
        self.service_log.setPlaceholderText("Log del servizio")
        layout.addWidget(QLabel("Ultime righe del log del servizio:", page))
        layout.addWidget(self.service_log)
        return page

    def refresh_audit(self) -> None:
        events = control.audit_tail(self.remote, 500)
        if self.failures_only.isChecked():
            events = [e for e in events if not e.get("ok", True)]
        self.audit_table.setRowCount(len(events))
        for row, entry in enumerate(events):
            try:
                when = datetime.fromisoformat(str(entry.get("time"))).astimezone().strftime("%d/%m/%Y %H:%M:%S")
            except ValueError:
                when = str(entry.get("time", ""))
            details = ", ".join(f"{k}={v}" for k, v in entry.items() if k not in ("time", "event", "user", "ip", "ok", "agent"))
            values = [when, EVENT_LABELS.get(str(entry.get("event")), str(entry.get("event"))), str(entry.get("user") or ""),
                      str(entry.get("ip") or ""), details]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if not entry.get("ok", True):
                    item.setForeground(Qt.GlobalColor.red)
                self.audit_table.setItem(row, col, item)
        try:
            lines = control.service_log(self.config).read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
        except OSError:
            lines = []
        self.service_log.setPlainText("\n".join(lines))
        self.service_log.verticalScrollBar().setValue(self.service_log.verticalScrollBar().maximum())


def main(argv: list[str] | None = None) -> None:
    import argparse

    parser = argparse.ArgumentParser(prog="python -m web_remote gestione", description="Gestione dell'accesso remoto")
    parser.add_argument("-c", "--config", default="config/plant.yaml")
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("scada-lite — Gestione remota")
    try:
        config = ConfigFile.load(Path(args.config))
        dialog = RemoteManagerDialog(config)
    except (ConfigError, OSError) as exc:
        QMessageBox.critical(None, "Gestione remota", f"Configurazione non valida: {exc}")
        sys.exit(2)
    dialog.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
