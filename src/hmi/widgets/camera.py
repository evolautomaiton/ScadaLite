"""Telecamera: mostra le immagini di una telecamera di `cameras.yaml` (istantanee JPEG o MJPEG).

La pagina nomina solo la telecamera: indirizzo, credenziali e frequenza sono in cameras.yaml
(Modifica > Telecamere…). Le immagini arrivano solo mentre l'oggetto è visibile; se non ne
arrivano di nuove l'ultima resta, velata, con l'indicazione «Segnale assente».
Un clic in esercizio la apre ingrandita in una finestra.
props: camera (nome, accetta {parametro} nelle pop-up), fit (contain | cover | stretch),
       show_time (ora dell'immagine), zoom (clic = finestra ingrandita)
"""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QImage, QMouseEvent, QPainter, QPaintEvent
from PySide6.QtWidgets import QDialog, QVBoxLayout, QWidget

from scada_core.cameras import CameraFeed, current_hub

from .base import MUTED_COLOR, TEXT_COLOR, HmiWidget, PropDef, register_widget

FITS = ("contain", "cover", "stretch")
POLL_MS = 150


def _target(image: QImage, area: QRectF, fit: str) -> QRectF:
    if fit == "stretch" or image.isNull() or image.width() == 0 or image.height() == 0:
        return area
    sx, sy = area.width() / image.width(), area.height() / image.height()
    scale = max(sx, sy) if fit == "cover" else min(sx, sy)
    w, h = image.width() * scale, image.height() * scale
    return QRectF(area.center().x() - w / 2, area.center().y() - h / 2, w, h)


class CameraView(QWidget):
    """Disegno dell'ultima immagine di un flusso, con titolo, ora e stato."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.feed: CameraFeed | None = None
        self.camera = ""
        self.title = ""
        self.fit = "contain"
        self.show_time = True
        self.placeholder = ""
        self.image = QImage()
        self.stamp = 0.0
        self._seq = -1
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.poll)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

    def set_feed(self, feed: CameraFeed | None) -> None:
        self.feed = feed
        self._seq = -1
        self.image = QImage()
        if feed is not None and not self._timer.isActive():
            self._timer.start(POLL_MS)
        elif feed is None:
            self._timer.stop()
        self.poll()

    def poll(self, force: bool = False) -> None:
        """Ultima immagine del flusso; solo se l'oggetto è visibile (`force`: anche se non lo è)."""
        feed = self.feed
        if feed is None or not (force or self.isVisible()):
            return
        feed.touch()
        frame = feed.latest()
        if frame is not None and frame.seq != self._seq:
            self._seq = frame.seq
            image = QImage.fromData(frame.data)
            if not image.isNull():
                self.image = image
                self.stamp = frame.stamp
        self.update()

    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().showEvent(event)
        self.poll()

    @property
    def signal_lost(self) -> bool:
        feed = self.feed
        if feed is None:
            return False
        frame = feed.latest()
        return frame is None or datetime.now().timestamp() - frame.stamp > feed.stale_after()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        area = QRectF(self.rect())
        painter.fillRect(area, QColor("#0b0e11"))
        lost = self.signal_lost
        if not self.image.isNull():
            painter.save()
            painter.setClipRect(area)
            if lost:
                painter.setOpacity(0.35)
            painter.drawImage(_target(self.image, area, self.fit), self.image)
            painter.restore()
        small = QFont(self.font())
        small.setPixelSize(max(10, min(14, int(area.height() / 12))))
        painter.setFont(small)
        band = small.pixelSize() + 8
        if self.title:
            self._label(painter, QRectF(0, 0, area.width(), band), self.title, Qt.AlignmentFlag.AlignLeft)
        if self.show_time and self.stamp and not self.image.isNull():
            stamp = datetime.fromtimestamp(self.stamp).strftime("%d/%m/%Y %H:%M:%S")
            self._label(painter, QRectF(0, area.height() - band, area.width(), band), stamp, Qt.AlignmentFlag.AlignRight)
        message = ""
        if self.feed is None:
            message = self.placeholder
        elif lost:
            error = self.feed.error
            message = ("Segnale assente" if not self.image.isNull() else "In attesa dell'immagine…") + (f"\n{error}" if error else "")
        if message:
            painter.setPen(QColor(MUTED_COLOR if self.feed is None else "#f39c12"))
            painter.drawText(area.adjusted(8, band, -8, -band), int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap), message)

    @staticmethod
    def _label(painter: QPainter, rect: QRectF, text: str, align: Qt.AlignmentFlag) -> None:
        metrics = painter.fontMetrics()
        width = min(rect.width(), metrics.horizontalAdvance(text) + 16)
        box = QRectF(rect.right() - width if align == Qt.AlignmentFlag.AlignRight else rect.left(), rect.top(), width, rect.height())
        painter.fillRect(box, QColor(0, 0, 0, 140))
        painter.setPen(QColor(TEXT_COLOR))
        painter.drawText(box.adjusted(6, 0, -6, 0), int(align | Qt.AlignmentFlag.AlignVCenter),
                         metrics.elidedText(text, Qt.TextElideMode.ElideRight, int(box.width() - 12)))


class CameraDialog(QDialog):
    """Telecamera ingrandita (clic sull'oggetto in esercizio)."""

    def __init__(self, source: CameraView, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(source.title or source.camera)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.view = CameraView(self)
        self.view.title, self.view.camera, self.view.fit, self.view.show_time = source.title, source.camera, "contain", source.show_time
        layout.addWidget(self.view)
        screen = (parent or source).screen().availableGeometry()
        self.resize(int(screen.width() * 0.75), int(screen.height() * 0.75))
        self.view.set_feed(source.feed)


@register_widget
class CameraWidget(HmiWidget):
    type_name = "camera"
    display_name = "Telecamera"
    default_size = (320, 200)
    tag_kind = "none"
    label_caption = "Titolo"
    label_placeholder = "sovrimpresso in alto (vuoto = nessuno)"
    props_schema = (
        PropDef("camera", "Telecamera", "camera", None, help="telecamera di Modifica > Telecamere… (nelle pop-up anche {parametro})"),
        PropDef("fit", "Adattamento", "choice", "contain", FITS),
        PropDef("show_time", "Mostra ora dell'immagine", "bool", True),
        PropDef("zoom", "Clic = finestra ingrandita", "bool", True),
    )

    def build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.view = CameraView(self)
        self.view.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self.view)
        self.refresh_camera()

    @property
    def camera(self) -> str:
        return str(self.prop("camera") or "").strip()

    def refresh_camera(self) -> None:
        """(Ri)collega il flusso, es. dopo una modifica di cameras.yaml."""
        view = self.view
        view.camera = self.camera
        view.title = self.spec.label or ""
        view.fit = str(self.prop("fit", "contain"))
        view.show_time = bool(self.prop("show_time", True))
        hub = current_hub()
        feed = hub.get(self.camera) if hub is not None and self.camera else None
        view.placeholder = f"Telecamera\n{self.camera or '(non scelta)'}"
        view.set_feed(feed)
        if hasattr(self, "_badge"):
            self._refresh_quality()

    def config_problem(self) -> str:
        if not self.camera:
            return "nessuna telecamera scelta"
        hub = current_hub()
        if hub is None or hub.get(self.camera) is None:
            return f"telecamera {self.camera!r} non configurata (Modifica > Telecamere…)"
        return ""

    def mousePressEvent(self, event: QMouseEvent) -> None:
        event.accept()   # senza, il rilascio non arriverebbe a questo oggetto

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if (event.button() == Qt.MouseButton.LeftButton and not self.edit_mode and self.prop("zoom", True)
                and self.view.feed is not None and self.rect().contains(event.position().toPoint())):
            CameraDialog(self.view, self.dialog_parent()).show()
        super().mouseReleaseEvent(event)

    def detach(self) -> None:
        self.view.set_feed(None)
        super().detach()
