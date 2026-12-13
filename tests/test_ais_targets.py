"""Oggetto HMI «Bersagli AIS» e tag AIS.targets."""

from __future__ import annotations

import json
import math

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from hmi.project import WidgetSpec
from hmi.tag_bus import TagBus
from hmi.widgets import WIDGET_TYPES, create_widget
from hmi.widgets.ais_targets import RANGES, detail_lines, format_latlon, parse_targets
from plc_daemon.ais import AisTracker, parse_ais_address
from scada_core.models import DataType, Quality, TagDefinition, TagValue
from scada_core.registry import TagRegistry


def scenario() -> AisTracker:
    tracker = AisTracker(clock=lambda: 100.0)
    tracker.update_own(lat=45.0, lon=10.0, sog=10.0, cog=0.0, mmsi=247999999)

    def at(distance: float, bearing: float) -> dict[str, float]:
        return {"lat": 45 + distance * math.cos(math.radians(bearing)) / 60,
                "lon": 10 + distance * math.sin(math.radians(bearing)) / 60 / math.cos(math.radians(45))}

    tracker.update_target(247000001, "A", **at(2.0, 0), sog=10.0, cog=180.0, name="ROTTA OPPOSTA", ship_type=70, nav_status=0)
    tracker.update_target(247000002, "B", **at(1.0, 90), sog=0.0, cog=0.0, name="FERMA")
    tracker.update_target(247000003, "A", **at(7.5, 200), sog=12.0, cog=90.0, name="LONTANA")
    tracker.update_target(247000004, "A", name="SENZA POSIZIONE")
    return tracker


def test_snapshot_json_sorted_by_distance():
    data = json.loads(scenario().value(parse_ais_address("AIS.targets")))
    assert data["own"]["mmsi"] == 247999999 and data["total"] == 4
    assert [t["mmsi"] for t in data["targets"]] == [247000002, 247000001, 247000003, 247000004]   # senza posizione in fondo
    head_on = data["targets"][1]
    assert abs(head_on["dist"] - 2.0) < 0.01 and head_on["cpa"] < 0.01 and abs(head_on["tcpa"] - 6.0) < 0.1 and head_on["type_text"] == "carico"
    assert "dist" not in data["targets"][3]
    no_own = json.loads(AisTracker().snapshot())
    assert no_own == {"own": None, "targets": [], "total": 0}


def test_parse_and_format_helpers():
    assert parse_targets(None)[3] == "in attesa dei dati AIS"
    assert "non validi" in parse_targets("non json")[3]
    own, targets, total, error = parse_targets(scenario().snapshot())
    assert own is not None and total == 4 and error == "" and len(targets) == 4
    assert format_latlon(45.5, "N", "S") == "45°30,000'N" and format_latlon(-9.25, "E", "W") == "9°15,000'W"
    lines = detail_lines(targets[1])
    assert lines[0].startswith("ROTTA OPPOSTA  (MMSI 247000001") and "CPA 0,00 nm   TCPA 6,0 min" in lines


def test_widget_selects_ranks_and_zooms(qapp):
    registry = TagRegistry([TagDefinition("AIS_Targets", "AIS.targets", DataType.STRING),
                            TagDefinition("Wrong", "RMC.lat", DataType.DOUBLE)])
    bus = TagBus(lambda n, v: None)
    spec = WidgetSpec("ais", "ais_targets", 0, 0, 680, 400, "AIS_Targets", "Traffico", props={"range_nm": 5.5, "cpa_alarm_nm": 0.5})
    widget = create_widget(spec, bus, registry)
    widget.show()
    assert widget.range_nm == 6 and RANGES[widget.range_index] == 6                     # portata più vicina
    assert WIDGET_TYPES["ais_targets"].tag_problem(registry.get("Wrong")).startswith("Bersagli AIS si aspetta")
    assert WIDGET_TYPES["ais_targets"].tag_problem(registry.get("AIS_Targets")) == ""
    bus.publish(TagValue("AIS_Targets", scenario().snapshot(), Quality.GOOD))
    qapp.processEvents()
    widget.repaint()
    assert [mmsi for _, mmsi in widget._rows][:2] == [247000001, 247000002]              # pericolosa per prima
    assert widget.danger(widget.targets[1]) and not widget.danger(widget.targets[0])
    assert 247000003 not in [mmsi for _, mmsi in widget._hits]                           # oltre la portata (7,5 nm > 6)

    QTest.mouseClick(widget, Qt.MouseButton.LeftButton, pos=widget._rows[1][0].center().toPoint())
    assert widget.selected_mmsi == 247000002
    point = next(p for p, mmsi in widget._hits if mmsi == 247000001)
    QTest.mouseClick(widget, Qt.MouseButton.LeftButton, pos=QPoint(int(point.x()) + 3, int(point.y())))
    assert widget.selected_mmsi == 247000001
    QTest.mouseClick(widget, Qt.MouseButton.LeftButton, pos=widget._zoom["−"].center().toPoint())
    assert widget.range_nm == 8
    widget.repaint()
    assert 247000003 in [mmsi for _, mmsi in widget._hits]
    QTest.mouseClick(widget, Qt.MouseButton.LeftButton, pos=widget._zoom["+"].center().toPoint())
    QTest.mouseClick(widget, Qt.MouseButton.LeftButton, pos=widget._zoom["+"].center().toPoint())
    assert widget.range_nm == 4

    bus.publish(TagValue("AIS_Targets", json.dumps({"own": None, "targets": [], "total": 0}), Quality.GOOD))
    qapp.processEvents()
    assert widget.selected_mmsi is None and widget.targets == []
    widget.set_edit_mode(True)
    QTest.mouseClick(widget, Qt.MouseButton.LeftButton, pos=QPoint(50, 50))               # in modifica: nessuna selezione
    assert widget.selected_mmsi is None
