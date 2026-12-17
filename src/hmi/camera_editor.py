"""Finestra «Telecamere» (Modifica > Telecamere…): elenco delle telecamere di cameras.yaml.

Le password si possono scrivere come ${VARIABILE} d'ambiente, come per le connessioni ai PLC.
«Prova» legge un'immagine con le impostazioni scritte (anche non salvate) e la mostra.
"""

from __future__ import annotations

import copy
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from scada_core.cameras import MAX_INTERVAL_S, MIN_INTERVAL_S, MODES, CameraError, CameraSpec, check_cameras, fetch_one, save_cameras
from scada_core.config import expand_env
from scada_core.errors import ConfigError

MODE_LABELS = {"snapshot": "Istantanea JPEG (foto ricaricata)", "mjpeg": "Flusso MJPEG"}


class CameraEditorDialog(QDialog):
    def __init__(self, path: Path, cameras: list[CameraSpec], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Telecamere")
        self.path = path
        self.cameras = [copy.deepcopy(c) for c in cameras]
        self.saved: list[CameraSpec] | None = None
        self._current = -1
        self._loading = False
        self._executor = ThreadPoolExecutor(max_workers=1)
        self._probe: Future | None = None
        self._probe_timer = QTimer(self)
        self._probe_timer.timeout.connect(self._probe_done)

        layout = QHBoxLayout(self)
        left = QVBoxLayout()
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._select)
        left.addWidget(self.list)
        row = QHBoxLayout()
        for text, slot in (("Aggiungi", self.add), ("Duplica", self.duplicate), ("Elimina", self.remove)):
            button = QPushButton(text)
            button.clicked.connect(slot)
            row.addWidget(button)
        left.addLayout(row)
        layout.addLayout(left, 1)

        right = QVBoxLayout()
        self.form_box = QWidget()
        form = QFormLayout(self.form_box)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("es. ingresso (lettere, cifre, _ . -)")
        self.description_edit = QLineEdit()
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("http://192.168.0.50/snapshot.jpg  ·  sim = immagine simulata")
        self.url_edit.setToolTip("Indirizzo dell'istantanea JPEG o del flusso MJPEG della telecamera (vedi il manuale della telecamera)")
        self.mode_combo = QComboBox()
        for mode in MODES:
            self.mode_combo.addItem(MODE_LABELS[mode], mode)
        self.interval_spin = QDoubleSpinBox()
        self.interval_spin.setRange(MIN_INTERVAL_S, MAX_INTERVAL_S)
        self.interval_spin.setDecimals(1)
        self.interval_spin.setSuffix(" s")
        self.interval_spin.setToolTip("Istantanea: ogni quanto si ricarica la foto. MJPEG: un'immagine ogni… (le altre si scartano)")
        self.user_edit = QLineEdit()
        self.user_edit.setPlaceholderText("vuoto = nessuna autenticazione")
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setPlaceholderText("consigliato: ${VARIABILE} d'ambiente")
        self.timeout_spin = QDoubleSpinBox()
        self.timeout_spin.setRange(0.5, 120)
        self.timeout_spin.setDecimals(1)
        self.timeout_spin.setSuffix(" s")
        self.verify_check = QCheckBox("Verifica il certificato HTTPS")
        self.verify_check.setToolTip("Togliere se la telecamera usa un certificato proprio (autofirmato)")
        form.addRow("Nome", self.name_edit)
        form.addRow("Descrizione", self.description_edit)
        form.addRow("Indirizzo", self.url_edit)
        form.addRow("Modo", self.mode_combo)
        form.addRow("Intervallo", self.interval_spin)
        form.addRow("Utente", self.user_edit)
        form.addRow("Password", self.password_edit)
        form.addRow("Timeout", self.timeout_spin)
        form.addRow("", self.verify_check)
        for edit in (self.name_edit, self.description_edit, self.url_edit, self.user_edit, self.password_edit):
            edit.textEdited.connect(self._store)
        self.mode_combo.currentIndexChanged.connect(self._store)
        self.interval_spin.valueChanged.connect(self._store)
        self.timeout_spin.valueChanged.connect(self._store)
        self.verify_check.toggled.connect(self._store)
        right.addWidget(self.form_box)

        probe_row = QHBoxLayout()
        self.probe_button = QPushButton("Prova")
        self.probe_button.setToolTip("Legge un'immagine con queste impostazioni")
        self.probe_button.clicked.connect(self.probe)
        probe_row.addWidget(self.probe_button)
        self.probe_label = QLabel("")
        self.probe_label.setWordWrap(True)
        probe_row.addWidget(self.probe_label, 1)
        right.addLayout(probe_row)
        self.preview = QLabel()
        self.preview.setFixedSize(320, 180)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setStyleSheet("background:#0b0e11; color:#8a949e;")
        right.addWidget(self.preview, 0, Qt.AlignmentFlag.AlignHCenter)
        right.addStretch(1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Salva")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Annulla")
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        right.addWidget(buttons)
        layout.addLayout(right, 2)

        self._refresh_list()
        self.list.setCurrentRow(0 if self.cameras else -1)
        self._select(self.list.currentRow())
        self.resize(820, 480)

    # ---- elenco ----
    def _refresh_list(self) -> None:
        row = self.list.currentRow()
        self.list.blockSignals(True)
        self.list.clear()
        for camera in self.cameras:
            self.list.addItem(f"{camera.name}  ·  {camera.description}" if camera.description else camera.name or "(senza nome)")
        self.list.blockSignals(False)
        if 0 <= row < self.list.count():
            self.list.setCurrentRow(row)

    def _unique_name(self, base: str) -> str:
        taken = {c.name for c in self.cameras}
        n = 1
        while f"{base}{n}" in taken:
            n += 1
        return f"{base}{n}"

    def add(self) -> None:
        self.cameras.append(CameraSpec(self._unique_name("telecamera"), url="http://"))
        self._refresh_list()
        self.list.setCurrentRow(len(self.cameras) - 1)
        self.url_edit.setFocus()

    def duplicate(self) -> None:
        if not 0 <= self._current < len(self.cameras):
            return
        camera = copy.deepcopy(self.cameras[self._current])
        camera.name = self._unique_name(camera.name + "_")
        self.cameras.append(camera)
        self._refresh_list()
        self.list.setCurrentRow(len(self.cameras) - 1)

    def remove(self) -> None:
        if not 0 <= self._current < len(self.cameras):
            return
        del self.cameras[self._current]
        self._current = -1
        self._refresh_list()
        self.list.setCurrentRow(min(self.list.count() - 1, max(0, self.list.currentRow())))
        self._select(self.list.currentRow())

    # ---- modulo ----
    def _select(self, row: int) -> None:
        self._current = row
        valid = 0 <= row < len(self.cameras)
        self.form_box.setEnabled(valid)
        self.probe_button.setEnabled(valid)
        self.preview.clear()
        self.probe_label.clear()
        if not valid:
            return
        camera = self.cameras[row]
        self._loading = True
        self.name_edit.setText(camera.name)
        self.description_edit.setText(camera.description)
        self.url_edit.setText(camera.url)
        self.mode_combo.setCurrentIndex(max(0, self.mode_combo.findData(camera.mode)))
        self.interval_spin.setValue(camera.interval_s)
        self.user_edit.setText(camera.username)
        self.password_edit.setText(camera.password)
        self.timeout_spin.setValue(camera.timeout_s)
        self.verify_check.setChecked(camera.verify_tls)
        self._loading = False

    def _store(self) -> None:
        if self._loading or not 0 <= self._current < len(self.cameras):
            return
        camera = self.cameras[self._current]
        camera.name = self.name_edit.text().strip()
        camera.description = self.description_edit.text().strip()
        camera.url = self.url_edit.text().strip()
        camera.mode = str(self.mode_combo.currentData())
        camera.interval_s = round(self.interval_spin.value(), 1)
        camera.username = self.user_edit.text().strip()
        camera.password = self.password_edit.text()
        camera.timeout_s = round(self.timeout_spin.value(), 1)
        camera.verify_tls = self.verify_check.isChecked()
        item = self.list.item(self._current)
        if item is not None:
            item.setText(f"{camera.name}  ·  {camera.description}" if camera.description else camera.name or "(senza nome)")

    # ---- prova ----
    def probe(self) -> None:
        if not 0 <= self._current < len(self.cameras) or self._probe is not None:
            return
        try:
            spec = CameraSpec(**{k: expand_env(v) if isinstance(v, str) else v for k, v in vars(self.cameras[self._current]).items()})
        except ConfigError as exc:
            self.probe_label.setText(f"⚠ {exc}")
            return
        problems = spec.problems()
        if problems:
            self.probe_label.setText("⚠ " + "; ".join(problems))
            return
        self.probe_label.setText("Lettura in corso…")
        self.probe_button.setEnabled(False)
        self._probe = self._executor.submit(fetch_one, spec)
        self._probe_timer.start(100)

    def _probe_done(self) -> None:
        future = self._probe
        if future is None or not future.done():
            return
        self._probe_timer.stop()
        self._probe = None
        self.probe_button.setEnabled(0 <= self._current < len(self.cameras))
        try:
            data, kind = future.result()
        except CameraError as exc:
            self.probe_label.setText(f"⚠ {exc}")
            self.preview.clear()
            return
        except Exception as exc:  # noqa: BLE001
            self.probe_label.setText(f"⚠ errore: {exc}")
            self.preview.clear()
            return
        image = QImage.fromData(data)
        if image.isNull():
            self.probe_label.setText("⚠ immagine ricevuta ma non leggibile")
            return
        self.probe_label.setText(f"✓ immagine ricevuta: {image.width()}×{image.height()}, {len(data) / 1024:.1f} kB ({kind})")
        self.preview.setPixmap(QPixmap.fromImage(image).scaled(self.preview.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                                                Qt.TransformationMode.SmoothTransformation))

    # ---- salvataggio ----
    def save(self) -> None:
        problems = check_cameras(self.cameras)
        if problems:
            QMessageBox.warning(self, "Telecamere", "Da correggere:\n• " + "\n• ".join(problems))
            return
        try:
            save_cameras(self.path, self.cameras)
        except (ConfigError, OSError) as exc:
            QMessageBox.critical(self, "Telecamere", f"Salvataggio non riuscito: {exc}")
            return
        self.saved = self.cameras
        self.accept()

    def done(self, result: int) -> None:  # noqa: D401 - chiusura: si ferma il thread di prova
        self._probe_timer.stop()
        self._executor.shutdown(wait=False, cancel_futures=True)
        super().done(result)
