"""Immagine (SVG, PNG, JPG...) posizionabile; portata sullo sfondo fa da decorazione/sinottico.

In esercizio non intercetta i click: i comandi sopra o sotto restano utilizzabili.
props: file (percorso relativo alla cartella del progetto), fit (contain | cover | stretch | center | tile),
       opacity (0..1, default 1)
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPen

from ..graphics import FITS, ImageAsset, load_image, resolve_path
from .base import MUTED_COLOR, HmiWidget, PropDef, register_widget


@register_widget
class ImageWidget(HmiWidget):
    type_name = "image"
    display_name = "Immagine"
    default_size = (160, 120)
    tag_kind = "none"
    uses_label = False
    passive = True
    props_schema = (
        PropDef("file", "File", "file", None, help="SVG, PNG, JPG…: percorso relativo alla cartella del progetto"),
        PropDef("fit", "Adattamento", "choice", "contain", FITS),
        PropDef("opacity", "Opacità (0–1)", "float", 1.0),
    )

    def asset(self) -> ImageAsset | None:
        file = self.prop("file")
        return load_image(resolve_path(str(file), self.base_dir)) if file else None

    def config_problem(self) -> str:
        asset = self.asset()
        return asset.error if asset is not None else ""

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        asset = self.asset()
        if asset is not None and asset.ok:
            asset.draw(painter, QRectF(self.rect()), str(self.prop("fit", "contain")), float(self.prop("opacity", 1.0)))
            return
        # segnaposto: nessun file o file non leggibile
        painter.setPen(QPen(QColor(MUTED_COLOR), 1, Qt.PenStyle.DashLine))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))
        painter.drawLine(0, 0, self.width(), self.height())
        painter.drawLine(0, self.height(), self.width(), 0)
        text = "Immagine" if asset is None else (asset.path.name or "Immagine")
        painter.fillRect(self.rect().adjusted(self.width() // 4, self.height() // 2 - 10, -self.width() // 4, -(self.height() // 2 - 10)), QColor("#1e2329"))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, text)
