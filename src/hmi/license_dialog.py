"""Finestra «Licenza»: stato, codice richiesta di questo PC e attivazione offline."""

from __future__ import annotations

from html import escape
from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase, QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from scada_core.config import ConfigFile
from scada_core.licensing import (
    CUSTOMER_FIELDS,
    CUSTOMER_LABELS,
    EDITION_LABELS,
    OPTION_LABELS,
    OPTIONS,
    LicenseError,
    LicenseStatus,
    install_license,
    request_code,
)


def status_html(status: LicenseStatus, *, tags: int | None = None, pages: int | None = None) -> str:
    lic = status.license
    rows: list[tuple[str, str]] = []
    if lic.is_demo:
        rows.append(("Edizione", "<b style='color:#f39c12'>DEMO</b> — tutte le funzioni, nessun limite di tempo; "
                                 "comunicazione con i PLC disattivata (valori simulati)"))
    else:
        rows.append(("Edizione", f"<b>{escape(EDITION_LABELS.get(lic.edition, lic.edition))}</b>"
                                 + (" — solo esecuzione, editor disattivato" if not lic.editor else "")))
        rows.append(("Seriale", escape(lic.serial)))
        for key in CUSTOMER_FIELDS:
            if lic.customer.get(key):
                rows.append((CUSTOMER_LABELS[key], escape(lic.customer[key])))

        def limit(used: int | None, maximum: int | None, ending: str) -> str:
            text = f"illimitat{ending}" if not maximum else str(maximum)
            return f"{used} usat{ending} su {text}" if used is not None else text

        rows.append(("Tag", limit(tags, lic.max_tags, "i")))
        rows.append(("Pagine", limit(pages, lic.max_pages, "e")))
        rows.append(("Opzioni", " &nbsp; ".join(
            f"{'<span style=color:#2ecc40>✔</span>' if lic.allows(o) else '<span style=color:#e74c3c>✘</span>'} "
            f"{OPTION_LABELS[o]}" for o in OPTIONS)))
        if lic.expires:
            rows.append(("Scadenza", f"{lic.expires:%d/%m/%Y}"))
        if lic.max_hours:
            used = status.hours_used or 0.0
            rows.append(("Ore di utilizzo", f"{used:.1f} su {lic.max_hours:g}"))
        if lic.issued:
            rows.append(("Emessa il", f"{lic.issued:%d/%m/%Y}"))
    if status.problem:
        rows.append(("Attenzione", f"<span style='color:#e74c3c'>{escape(status.problem)}</span>"))
    if status.limit_problems:
        rows.append(("Limiti superati", "<span style='color:#e74c3c'>" + escape("; ".join(status.limit_problems))
                     + " — comunicazione PLC disattivata</span>"))
    body = "".join(f"<tr><td style='padding:2px 12px 2px 0; color:#555'>{k}</td><td>{v}</td></tr>" for k, v in rows)
    return f"<table>{body}</table>"


class LicenseDialog(QDialog):
    """`on_installed` viene chiamata dopo l'attivazione (ricarica sorgente e limiti)."""

    def __init__(self, status: LicenseStatus, config: ConfigFile | None, parent: QWidget | None = None, *,
                 tags: int | None = None, pages: int | None = None,
                 on_installed: Callable[[], LicenseStatus] | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Licenza scada-lite")
        self.config = config
        self.on_installed = on_installed
        self.installed = False
        self._tags, self._pages = tags, pages
        layout = QVBoxLayout(self)

        self.status_label = QLabel(status_html(status, tags=tags, pages=pages))
        self.status_label.setTextFormat(Qt.TextFormat.RichText)
        self.status_label.setWordWrap(True)
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box = QGroupBox("Licenza in uso")
        QVBoxLayout(box).addWidget(self.status_label)
        layout.addWidget(box)

        mono = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        req = QGroupBox("Codice richiesta di questo PC")
        req_layout = QVBoxLayout(req)
        req_layout.addWidget(QLabel("Inviare questo codice al fornitore per ricevere la licenza:"))
        row = QHBoxLayout()
        self.code_edit = QLineEdit(request_code())
        self.code_edit.setReadOnly(True)
        code_font = mono
        code_font.setPointSize(code_font.pointSize() + 3)
        self.code_edit.setFont(code_font)
        row.addWidget(self.code_edit, 1)
        copy = QPushButton("Copia")
        copy.clicked.connect(self.copy_code)
        row.addWidget(copy)
        req_layout.addLayout(row)
        layout.addWidget(req)

        act = QGroupBox("Attivazione")
        act_layout = QVBoxLayout(act)
        act_layout.addWidget(QLabel("Incollare il testo della licenza ricevuta, oppure importare il file .lic:"))
        self.text = QPlainTextEdit()
        self.text.setFont(mono)
        self.text.setPlaceholderText("-----INIZIO LICENZA-----\nSLL1.…\n-----FINE LICENZA-----")
        self.text.setMinimumHeight(110)
        act_layout.addWidget(self.text)
        buttons = QHBoxLayout()
        self.import_button = QPushButton("Importa file…")
        self.import_button.clicked.connect(self.import_file)
        self.activate_button = QPushButton("Attiva")
        self.activate_button.clicked.connect(lambda: self.activate(self.text.toPlainText()))
        buttons.addWidget(self.import_button)
        buttons.addStretch(1)
        buttons.addWidget(self.activate_button)
        act_layout.addLayout(buttons)
        if config is None:
            act.setEnabled(False)
            act.setToolTip("Nessuna configurazione dell'impianto: attivare da  scada licenza")
        layout.addWidget(act)

        close = QDialogButtonBox()
        close.addButton("Chiudi", QDialogButtonBox.ButtonRole.RejectRole)
        close.rejected.connect(self.reject)
        layout.addWidget(close)
        self.resize(640, 560)

    def copy_code(self) -> None:
        QGuiApplication.clipboard().setText(self.code_edit.text())

    def import_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Importa licenza", str(Path.home()), "Licenza (*.lic *.txt);;Tutti (*)")
        if not path:
            return
        try:
            text = Path(path).read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            QMessageBox.critical(self, "Licenza", f"File non leggibile:\n{exc}")
            return
        self.text.setPlainText(text)
        self.activate(text)

    def activate(self, text: str, *, quiet: bool = False) -> bool:
        if self.config is None or not text.strip():
            return False
        try:
            lic = install_license(self.config, text)
        except (LicenseError, OSError) as exc:
            if not quiet:
                QMessageBox.critical(self, "Licenza non valida", str(exc))
            return False
        self.installed = True
        status = self.on_installed() if self.on_installed else None
        if status is not None:
            self.status_label.setText(status_html(status, tags=self._tags, pages=self._pages))
        if not quiet:
            QMessageBox.information(self, "Licenza attivata",
                                    f"Licenza {lic.serial} ({lic.label}) attivata.\n\n"
                                    "Daemon e accesso remoto la applicano da soli entro pochi secondi o "
                                    "al prossimo avvio.")
        return True
