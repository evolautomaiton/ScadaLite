"""Data e ora del PC dell'impianto, aggiornate ogni secondo.

Ha lo stile del Testo (carattere, colori, sfondo, bordo, allineamento); il formato è un testo con
segnaposto, per esempio "{weekday} {date} {time}" -> "lunedì 21/12/2026 14:05:09":
  {date} 21/12/2026  {time} 14:05:09  {hm} 14:05  {weekday} lunedì  {day} 21  {month} 12
  {month_name} dicembre  {year} 2026  {hour} 14  {minute} 05  {second} 09  {week} 52 (settimana ISO)
Nell'accesso remoto mostra l'ora del server dell'impianto, non quella del dispositivo.
"""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QTimer

from .base import PropDef, register_widget
from .text import TextWidget

WEEKDAYS = ("lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica")
MONTHS = ("gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno",
          "luglio", "agosto", "settembre", "ottobre", "novembre", "dicembre")
DEFAULT_FORMAT = "{date} {time}"
PLACEHOLDERS = ("date", "time", "hm", "weekday", "day", "month", "month_name", "year", "hour", "minute", "second", "week")


def format_clock(pattern: str, now: datetime) -> str:
    values = {
        "date": now.strftime("%d/%m/%Y"),
        "time": now.strftime("%H:%M:%S"),
        "hm": now.strftime("%H:%M"),
        "weekday": WEEKDAYS[now.weekday()],
        "day": f"{now.day:02d}",
        "month": f"{now.month:02d}",
        "month_name": MONTHS[now.month - 1],
        "year": str(now.year),
        "hour": f"{now.hour:02d}",
        "minute": f"{now.minute:02d}",
        "second": f"{now.second:02d}",
        "week": str(now.isocalendar()[1]),
    }
    text = pattern
    for key in sorted(values, key=len, reverse=True):   # {month_name} prima di {month}
        text = text.replace("{" + key + "}", values[key])
    return text


@register_widget
class ClockWidget(TextWidget):
    type_name = "clock"
    display_name = "Data e ora"
    default_size = (220, 40)
    default_props = {"text": DEFAULT_FORMAT, "align": "center"}
    tag_kind = "none"
    props_schema = (
        PropDef("text", "Formato", "str", DEFAULT_FORMAT,
                help="{date} {time} {hm} {weekday} {day} {month} {month_name} {year} {hour} {minute} {second} {week}"),
        *(p for p in TextWidget.props_schema if p.key not in ("text", "decimals")),
    )

    def build(self) -> None:
        super().build()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._tick)
        self._schedule()

    def _schedule(self) -> None:
        # allineato al cambio del secondo, così l'ora non resta indietro fino a quasi un secondo
        now = datetime.now()
        self._timer.start(max(20, 1000 - now.microsecond // 1000 + 5))

    def _tick(self) -> None:
        if self.isVisible():
            self.update()
        self._schedule()

    def text(self) -> str:
        return format_clock(str(self.prop("text", DEFAULT_FORMAT) or DEFAULT_FORMAT), datetime.now())

    def detach(self) -> None:
        super().detach()
        self._timer.stop()
