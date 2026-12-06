"""Finestra Info: versione, autore e contatti, ambiente di esecuzione, licenza ed EULA.

I testi di licenza ed EULA stanno in `hmi/legal/licenza.txt` e `hmi/legal/eula.txt` (inclusi
nel pacchetto): si aggiornano senza toccare il codice.
"""

from __future__ import annotations

import importlib.metadata as metadata
import platform
import sys
from html import escape
from pathlib import Path

from PySide6 import __version__ as pyside_version
from PySide6.QtCore import Qt, qVersion
from PySide6.QtGui import QFontDatabase, QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

PRODUCT = "scada-lite"
DESCRIPTION = "SCADA leggero: acquisizione dai PLC, registrazione storica e HMI configurabile"
AUTHOR = "Frederic Alfano"
COMPANY = "Evol Automation Italia"
COPYRIGHT = "© 2026 Frederic Alfano. Tutti i diritti riservati."
LICENSE_KIND = "Software proprietario, licenza d'uso commerciale"
EMAIL = "evolautomatio@libero.it"

LEGAL_DIR = Path(__file__).with_name("legal")
TABS = ("info", "sistema", "licenza", "eula", "lgpl", "gpl")

# librerie mostrate nella scheda Sistema (utile per l'assistenza)
LIBRARIES = ("asyncua", "pycomm3", "pyserial", "python-can", "aiomysql", "PyMySQL", "pandas", "PyYAML", "loguru")


def version() -> str:
    try:
        return metadata.version(PRODUCT)
    except metadata.PackageNotFoundError:
        return "sviluppo"


def system_info() -> list[tuple[str, str]]:
    rows = [
        ("Sistema operativo", f"{platform.system()} {platform.release()} ({platform.machine()})"),
        ("Python", f"{platform.python_version()} ({sys.executable})"),
        ("Qt / PySide6", f"{qVersion()} / {pyside_version}"),
    ]
    for name in LIBRARIES:
        try:
            rows.append((name, metadata.version(name)))
        except metadata.PackageNotFoundError:
            rows.append((name, "non installata"))
    return rows


def legal_text(name: str) -> str:
    path = LEGAL_DIR / f"{name}.txt"
    try:
        return path.read_text(encoding="utf-8").lstrip("\n").rstrip()   # rientri dei titoli conservati
    except OSError:
        return f"Testo non disponibile ({path.name} mancante)."


class AboutDialog(QDialog):
    def __init__(self, parent: QWidget | None = None, tab: str = "info") -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Info su {PRODUCT}")
        self.resize(860, 600)
        layout = QVBoxLayout(self)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._info_tab(), "Informazioni")
        self.tabs.addTab(self._system_tab(), "Sistema")
        self.tabs.addTab(self._text_tab(legal_text("licenza")), "Licenza")
        self.tabs.addTab(self._text_tab(legal_text("eula")), "EULA")
        # testi delle licenze GNU delle librerie di terze parti (Qt/PySide6, asyncua, python-can)
        self.tabs.addTab(self._text_tab(legal_text("lgpl-3.0")), "LGPL v3")
        self.tabs.addTab(self._text_tab(legal_text("gpl-3.0")), "GPL v3")
        self.tabs.setCurrentIndex(TABS.index(tab) if tab in TABS else 0)
        layout.addWidget(self.tabs)

        buttons = QDialogButtonBox()
        buttons.addButton("Chiudi", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _info_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.info_label = QLabel(
            f"<h2 style='margin-bottom:0'>{PRODUCT}</h2>"
            f"<p style='color:#8a96a3; margin-top:2px'>{escape(DESCRIPTION)}</p>"
            f"<p><b>Versione</b> {escape(version())}</p>"
            f"<p><b>Creato da</b> {escape(AUTHOR)}</p>"
            f"<p><b>Contatti</b><br>{escape(COMPANY)}<br>"
            f"<a href='mailto:{EMAIL}'>{escape(EMAIL)}</a></p>"
            f"<p style='color:#8a96a3'>{escape(COPYRIGHT)}<br>{escape(LICENSE_KIND)}: "
            "vedere le schede Licenza ed EULA.<br>Librerie di terze parti: schede LGPL v3 e GPL v3.</p>"
        )
        self.info_label.setTextFormat(Qt.TextFormat.RichText)
        self.info_label.setOpenExternalLinks(True)
        self.info_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.info_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.info_label.setWordWrap(True)
        layout.addWidget(self.info_label)
        layout.addStretch(1)
        return page

    def _system_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        rows = [("scada-lite", version())] + system_info()
        self.system_text = "\n".join(f"{name}: {value}" for name, value in rows)
        view = self._text_view(self.system_text)
        layout.addWidget(view)
        copy = QPushButton("Copia negli appunti")
        copy.setToolTip("Da incollare nelle richieste di assistenza")
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.system_text))
        layout.addWidget(copy, 0, Qt.AlignmentFlag.AlignRight)
        return page

    def _text_tab(self, text: str) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(self._text_view(text))
        return page

    @staticmethod
    def _text_view(text: str) -> QPlainTextEdit:
        view = QPlainTextEdit(text)
        view.setReadOnly(True)
        view.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))   # testi allineati in colonne
        return view
