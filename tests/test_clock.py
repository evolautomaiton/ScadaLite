"""Oggetto «Data e ora»: formato a segnaposto, aggiornamento, nessun conflitto con i parametri delle pop-up."""

from __future__ import annotations

from datetime import datetime

import pytest

pytest.importorskip("PySide6")

from hmi.project import HmiProject, WidgetSpec  # noqa: E402
from hmi.tag_bus import TagBus  # noqa: E402
from hmi.widgets import WIDGET_TYPES, create_widget  # noqa: E402
from hmi.widgets.clock import ClockWidget, format_clock  # noqa: E402

from .test_hmi import Recorder  # noqa: E402

WHEN = datetime(2026, 12, 21, 14, 5, 9)


def test_format_placeholders():
    assert format_clock("{date} {time}", WHEN) == "21/12/2026 14:05:09"
    assert format_clock("{weekday} {day} {month_name} {year}", WHEN) == "lunedì 21 dicembre 2026"
    assert format_clock("{hm} · {hour}h{minute}m{second}s · {month} · sett. {week}", WHEN) == "14:05 · 14h05m09s · 12 · sett. 52"
    assert format_clock("Turno {date} {altro}", WHEN) == "Turno 21/12/2026 {altro}"   # le altre graffe restano
    assert format_clock("{weekday} {week}", datetime(2027, 1, 3)) == "domenica 53"


def test_clock_widget_shows_current_time(qapp, registry):
    assert WIDGET_TYPES["clock"] is ClockWidget and ClockWidget.tag_kind == "none"
    keys = {p.key for p in ClockWidget.props_schema}
    assert {"text", "font_size", "color", "background", "align"} <= keys and "decimals" not in keys
    spec = WidgetSpec(id="c", type="clock", x=0, y=0, width=200, height=40, props={"text": "{year}"})
    clock = create_widget(spec, TagBus(Recorder()), registry)
    assert clock.text() == str(datetime.now().year)
    assert clock._timer.isActive() and clock._timer.interval() <= 1005
    clock.detach()
    assert not clock._timer.isActive()


def test_clock_placeholders_are_not_popup_params(registry):
    project = HmiProject.from_dict({"pages": [
        {"id": "p", "widgets": [{"id": "c", "type": "clock", "props": {"text": "{date} {time}"}}]},
        {"id": "pop", "popup": True, "widgets": [{"id": "t", "type": "text", "props": {"text": "Motore {nome}"}},
                                                  {"id": "c2", "type": "clock", "props": {"text": "{hm}"}}]},
    ]})
    assert not [p for p in project.validate(registry, WIDGET_TYPES) if "parametri" in p]
    assert project.page_params(project.page("pop")) == ["nome"]
