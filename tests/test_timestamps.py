"""Ora dei campioni OPC UA: di norma quella del PC, così trend e storico non dipendono
dall'orologio del PLC; lo sfasamento dell'orologio del PLC si misura e si segnala."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from asyncua import ua
from loguru import logger

from plc_daemon.client import OpcUaTagSource, data_value_to_tag_value, format_skew
from plc_daemon.config import OpcUaConfig
from scada_core.errors import ConfigError
from scada_core.models import utc_now

PLC_BEHIND = datetime(2012, 1, 1, 0, 0, tzinfo=timezone.utc)   # orologio di un PLC mai impostato


def dv(value, stamp):
    return ua.DataValue(ua.Variant(value), SourceTimestamp=stamp, ServerTimestamp=stamp)


def config(**extra):
    return OpcUaConfig.from_dict({"endpoint": "opc.tcp://127.0.0.1:4840", **extra})


def test_samples_use_pc_time_by_default():
    before = utc_now()
    value = data_value_to_tag_value("Tank_Level", dv(12.5, PLC_BEHIND))
    assert value.value == 12.5 and before <= value.timestamp <= utc_now()
    assert data_value_to_tag_value("Tank_Level", dv(12.5, PLC_BEHIND), source_time=True).timestamp == PLC_BEHIND


def test_timestamps_setting():
    assert config().timestamps == "pc"
    assert config(timestamps="PLC").timestamps == "plc"
    with pytest.raises(ConfigError, match="timestamps"):
        config(timestamps="server")


def test_connection_editor_offers_the_setting():
    from scada_core.connections import DRIVERS

    field = next(f for f in DRIVERS["opcua"].fields if f.key == "timestamps")
    assert set(field.choices) >= {"pc", "plc"}


@pytest.fixture
def warnings():
    messages: list[str] = []
    sink = logger.add(lambda m: messages.append(m.record["message"]), level="WARNING")
    yield messages
    logger.remove(sink)


@pytest.mark.parametrize("mode", ["pc", "plc"])
def test_clock_skew_is_measured_and_reported_once(registry, warnings, mode):
    source = OpcUaTagSource(registry, config(timestamps=mode), name="plc1")
    node = ua.NodeId.from_string("ns=3;i=1")
    late = utc_now() - timedelta(hours=2, minutes=5)
    source._check_clock(node, dv(1, late))               # prima notifica: ora dell'ultima variazione, non misura
    assert source.clock_skew_s is None and not warnings
    source._check_clock(node, dv(2, late))
    assert source.clock_skew_s == pytest.approx(-7500, abs=5)
    assert len(warnings) == 1 and "indietro di 2 h 5 min" in warnings[0]
    assert ("timestamps: pc" in warnings[0]) == (mode == "plc")   # con l'ora del PC trend e storico sono già giusti
    source._check_clock(node, dv(3, late))
    assert len(warnings) == 1                              # niente raffica di avvisi


def test_small_skew_is_not_reported(registry, warnings):
    source = OpcUaTagSource(registry, config(), name="plc1")
    node = ua.NodeId.from_string("ns=3;i=1")
    for _ in range(3):
        source._check_clock(node, dv(1, utc_now() + timedelta(seconds=3)))
    assert source.clock_skew_s == pytest.approx(3, abs=1) and not warnings


def test_format_skew():
    assert format_skew(42) == "42 s" and format_skew(-125) == "2 min 5 s"
    assert format_skew(3600 * 5 + 60) == "5 h 1 min" and format_skew(86400 * 3 + 7200) == "3 g 2 h"


def test_trend_draws_future_samples_now(qapp, registry):
    pytest.importorskip("PySide6")
    from hmi.project import WidgetSpec
    from hmi.tag_bus import TagBus
    from hmi.widgets import create_widget
    from scada_core.models import TagValue

    from .test_hmi import Recorder

    spec = WidgetSpec(id="t", type="trend", x=0, y=0, width=400, height=200, props={"series": ["Tank_Level"], "history": False})
    trend = create_widget(spec, TagBus(Recorder()), registry)
    trend._on_series_value(TagValue("Tank_Level", 40.0, timestamp=utc_now() + timedelta(hours=1)))
    now = utc_now().timestamp()
    (t, v), = trend.visible_points("Tank_Level", now - 60, now + 1)
    assert v == 40.0 and abs(t - now) < 2
