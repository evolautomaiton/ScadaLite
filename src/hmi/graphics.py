"""Immagini per widget e sfondi pagina: SVG (vettoriale, nitido a ogni dimensione) e raster.

I percorsi nel progetto sono relativi alla cartella del file di progetto, così il progetto si
sposta insieme alla sua cartella `images/`. Le immagini caricate restano in cache finché il file
non cambia.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF, QSizeF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

IMAGE_FILTER = "Immagini (*.svg *.png *.jpg *.jpeg *.bmp *.gif *.webp);;Tutti i file (*)"
FITS = ("contain", "cover", "stretch", "center", "tile")


def resolve_path(file: str, base_dir: Path) -> Path:
    path = Path(file).expanduser()
    return path if path.is_absolute() else (base_dir / path)


def project_relative(path: Path, base_dir: Path) -> str:
    """Percorso da salvare nel progetto: relativo se dentro la cartella del progetto."""
    try:
        return path.resolve().relative_to(base_dir.resolve()).as_posix()
    except ValueError:
        return str(path.resolve())


class ImageAsset:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.error = ""
        self.svg: QSvgRenderer | None = None
        self.image: QImage | None = None
        if not path.is_file():
            self.error = f"file non trovato: {path}"
        elif path.suffix.lower() in (".svg", ".svgz"):
            renderer = QSvgRenderer(str(path))
            if renderer.isValid():
                self.svg = renderer
            else:
                self.error = f"SVG non valido: {path.name}"
        else:
            image = QImage(str(path))
            if image.isNull():
                self.error = f"formato immagine non leggibile: {path.name}"
            else:
                self.image = image

    @property
    def ok(self) -> bool:
        return not self.error

    def natural_size(self) -> QSizeF:
        if self.svg is not None:
            size = self.svg.defaultSize()
            return QSizeF(size) if size.isValid() and not size.isEmpty() else QSizeF(100, 100)
        if self.image is not None:
            return QSizeF(self.image.size())
        return QSizeF(1, 1)

    def draw(self, painter: QPainter, rect: QRectF, fit: str = "contain", opacity: float = 1.0) -> None:
        if not self.ok or rect.isEmpty():
            return
        painter.save()
        painter.setOpacity(max(0.0, min(1.0, opacity)))
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setClipRect(rect)
        natural = self.natural_size()
        if fit == "tile":
            w, h = natural.width(), natural.height()
            y = rect.top()
            while y < rect.bottom():
                x = rect.left()
                while x < rect.right():
                    self._render(painter, QRectF(x, y, w, h))
                    x += w
                y += h
        else:
            self._render(painter, target_rect(natural, rect, fit))
        painter.restore()

    def _render(self, painter: QPainter, target: QRectF) -> None:
        if self.svg is not None:
            self.svg.render(painter, target)
        elif self.image is not None:
            painter.drawImage(target, self.image)


def target_rect(natural: QSizeF, rect: QRectF, fit: str) -> QRectF:
    """Rettangolo in cui disegnare un'immagine di dimensione `natural` dentro `rect`."""
    if fit == "stretch" or natural.isEmpty():
        return QRectF(rect)
    if fit == "center":
        size = natural
    else:
        mode = Qt.AspectRatioMode.KeepAspectRatioByExpanding if fit == "cover" else Qt.AspectRatioMode.KeepAspectRatio
        size = natural.scaled(rect.size(), mode)
    return QRectF(
        rect.left() + (rect.width() - size.width()) / 2,
        rect.top() + (rect.height() - size.height()) / 2,
        size.width(),
        size.height(),
    )


_cache: dict[Path, tuple[float, ImageAsset]] = {}


def load_image(path: Path) -> ImageAsset:
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = -1.0
    cached = _cache.get(path)
    if cached is not None and cached[0] == mtime:
        return cached[1]
    asset = ImageAsset(path)
    _cache[path] = (mtime, asset)
    return asset
