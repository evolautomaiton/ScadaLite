"""Disegno di una linea sulla pagina in modalità modifica: dal punto iniziale al punto finale.

Un livello trasparente copre tutta la pagina (anche gli oggetti, così si può partire sopra
un'immagine) finché la linea non è disegnata:
- clic sul punto iniziale e trascinamento fino al finale, oppure due clic;
- aggancio alla griglia (Ctrl: libero), Maiusc: angoli multipli di 45°;
- Esc o tasto destro: annulla.
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QWidget

HINT = "Linea: clic sul punto iniziale e trascina fino al finale (o due clic) · Maiusc 45° · Ctrl senza griglia · Esc annulla"
MIN_LENGTH = 4   # più corto: è un clic, si aspetta il secondo


def constrain(start: QPointF, end: QPointF) -> QPointF:
    """Fine della linea portata all'angolo multiplo di 45° più vicino (orizzontale, verticale o
    diagonale), restando sulla griglia se lo sono i due punti."""
    dx, dy = end.x() - start.x(), end.y() - start.y()
    octant = round(math.atan2(dy, dx) / (math.pi / 4)) % 4    # 0 orizzontale, 2 verticale, 1/3 diagonali
    if octant == 0:
        return QPointF(end.x(), start.y())
    if octant == 2:
        return QPointF(start.x(), end.y())
    side = max(abs(dx), abs(dy))
    sx = 1 if (dx > 0 if dx else octant == 1) else -1
    sy = 1 if (dy > 0 if dy else octant == 1) else -1
    return QPointF(start.x() + sx * side, start.y() + sy * side)


class LineDrawLayer(QWidget):
    finished = Signal(QPointF, QPointF)   # punti iniziale e finale, in coordinate della pagina
    cancelled = Signal()

    def __init__(self, canvas: QWidget, grid: int, start: QPoint | None = None) -> None:
        super().__init__(canvas)
        self.grid = max(1, grid)
        self.setGeometry(canvas.rect())
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.start: QPointF | None = self.snap(QPointF(start)) if start is not None else None
        self.current: QPointF | None = self.start
        self._dragging = False
        self._closed = False
        self.raise_()
        self.show()
        self.setFocus()

    def snap(self, point: QPointF, free: bool = False) -> QPointF:
        x = min(max(0.0, point.x()), float(self.width()))
        y = min(max(0.0, point.y()), float(self.height()))
        if free:
            return QPointF(round(x), round(y))
        return QPointF(round(x / self.grid) * self.grid, round(y / self.grid) * self.grid)

    def _end(self, event: QMouseEvent) -> QPointF:
        free = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        point = self.snap(event.position(), free)
        if self.start is not None and event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            point = self.snap(constrain(self.start, point), True)
        return point

    def _long_enough(self, end: QPointF) -> bool:
        return self.start is not None and math.hypot(end.x() - self.start.x(), end.y() - self.start.y()) >= MIN_LENGTH

    # ---- eventi ----
    def mousePressEvent(self, event: QMouseEvent) -> None:
        event.accept()
        if event.button() == Qt.MouseButton.RightButton:
            self.cancel()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self.start is None:
            self.start = self.current = self.snap(event.position(), bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier))
            self._dragging = True
            self.update()
            return
        end = self._end(event)
        if self._long_enough(end):          # secondo clic (inizio già fissato, es. dopo il trascinamento dalla palette)
            self._finish(end)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self.current = self._end(event) if self.start is not None else self.snap(event.position())
        self.update()
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        event.accept()
        if not self._dragging or event.button() != Qt.MouseButton.LeftButton:
            return
        self._dragging = False
        end = self._end(event)
        if self._long_enough(end):          # trascinamento: la linea è fatta
            self._finish(end)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.cancel()
        else:
            event.accept()

    def _finish(self, end: QPointF) -> None:
        start = self.start
        assert start is not None
        self._closed = True
        self.hide()
        self.deleteLater()
        self.finished.emit(QPointF(start), QPointF(end))

    def cancel(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.hide()
        self.deleteLater()
        self.cancelled.emit()

    # ---- disegno ----
    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(52, 152, 219, 18))
        font = painter.font()
        metrics = painter.fontMetrics()
        band = QRectF(0, 0, self.width(), metrics.height() + 10)
        painter.fillRect(band, QColor(20, 26, 31, 225))
        painter.setPen(QColor("#f5b041"))
        painter.drawText(band.adjusted(8, 0, -8, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, HINT)
        if self.current is not None and self.start is None:
            painter.setPen(QPen(QColor("#f39c12"), 1))
            painter.drawLine(QPointF(self.current.x() - 8, self.current.y()), QPointF(self.current.x() + 8, self.current.y()))
            painter.drawLine(QPointF(self.current.x(), self.current.y() - 8), QPointF(self.current.x(), self.current.y() + 8))
        if self.start is None or self.current is None:
            return
        painter.setPen(QPen(QColor("#c8ced4"), 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(self.start, self.current)
        painter.setPen(QPen(QColor("#1b2026"), 1.5))
        painter.setBrush(QColor("#ffffff"))
        for p in (self.start, self.current):
            painter.drawEllipse(p, 5, 5)
        dx, dy = self.current.x() - self.start.x(), self.current.y() - self.start.y()
        if dx or dy:
            angle = (-math.degrees(math.atan2(dy, dx))) % 360
            text = f"{math.hypot(dx, dy):.0f} px · {angle:.0f}°"
            font.setPointSizeF(max(7.0, font.pointSizeF() - 1))
            painter.setFont(font)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(self.current + QPointF(10, -10), text)
