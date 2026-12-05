"""Tabella tag estesa, connessioni multiple, allarmi, configurazione modificabile."""

from __future__ import annotations

import asyncio
import shutil
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from plc_daemon.client import OpcUaTagSource, validate_node_id
from plc_daemon.simulator import SimulatedPlc, simulated_endpoints
from scada_core.alarms import AlarmEngine
from scada_core.config import ConfigFile
from scada_core.connections import ConnectionSpec, check_connections, load_connections, save_connections
from scada_core.errors import ConfigError
from scada_core.mock_source import MockTagSource
from scada_core.models import AlarmSpec, DataType, LogSpec, Quality, TagDefinition, TagValue
from scada_core.multi_source import MultiTagSource
from scada_core.registry import TagRegistry, read_tag_file, tag_from_row, write_tag_file
from scada_core.simulation import simulation_for
from scada_core.sources import build_source
from scada_core.tag_config import TagConfiguration

from .conftest import CONFIG_DIR


@pytest.fixture
def cfg_dir(tmp_path):
    """Copia modificabile della configurazione d'esempio."""
    target = tmp_path / "cfg"
    shutil.copytree(CONFIG_DIR, target)
    return target


def load(cfg_dir) -> ConfigFile:
    return ConfigFile.load(cfg_dir / "plant.yaml")


# ---- tabella tag ---------------------------------------------------------------------
def test_example_table_has_connections_logging_and_alarms(registry):
    tank = registry.get("Tank_Level")
    assert tank.connection == "plc1" and tank.poll_ms == 250 and tank.unit == "%"
    assert tank.log == LogSpec("periodic", 5.0, None)
    assert (tank.alarm.low, tank.alarm.high, tank.alarm.deadband) == (15, 85, 2)
    assert registry.get("Alarm_Active").alarm.on is True
    assert registry.get("Boiler_Fault").connection == "caldaia"
    assert {t.name for t in registry.alarm_tags()} == {"Alarm_Active", "Tank_Level", "Temperature", "Boiler_Temp", "Boiler_Pressure", "Boiler_Fault"}


@pytest.mark.parametrize("suffix", [".csv", ".xlsx"])
def test_table_roundtrip_keeps_everything(registry, tmp_path, suffix):
    tags = list(registry) + [TagDefinition("Extra", "ns=2;i=5", DataType.UINT16, extra={"area": "Linea 2", "unit": "pz"})]
    path = write_tag_file(tags, tmp_path / f"tags{suffix}")
    loaded = read_tag_file(path)
    fields = lambda t: (t, dict(t.extra), t.connection, t.poll_ms, t.log, t.alarm)  # noqa: E731
    assert [fields(t) for t in loaded] == [fields(t) for t in tags]
    if suffix == ".csv":
        header, first = path.read_text().splitlines()[:2]
        assert header.startswith("name,connection,node_id,data_type") and header.endswith(",area")
        assert ",Bool," in first  # nomi Siemens


def test_save_keeps_backup(registry, tmp_path):
    path = tmp_path / "tags.csv"
    path.write_text("old")
    write_tag_file(registry, path)
    assert (tmp_path / "tags.csv.bak").read_text() == "old" and "Tank_Level" in path.read_text()


@pytest.mark.parametrize(
    "row, fragment",
    [
        ({"alarm_on": "true", "data_type": "Real"}, "alarm_on vale solo"),
        ({"alarm_low": "5", "data_type": "Bool"}, "solo per i tag numerici"),
        ({"alarm_low": "90", "alarm_high": "10"}, "minore di alarm_high"),
        ({"log": "periodic"}, "log_interval_s"),
        ({"log": "sempre"}, "non valido"),
        ({"poll_ms": "5"}, "poll_ms"),
        ({"poll_ms": "abc"}, "non è un numero"),
        ({"name": "Due parole"}, "spazi"),
    ],
)
def test_row_validation(row, fragment):
    base = {"name": "T", "node_id": "ns=2;i=1", "data_type": "Real"}
    with pytest.raises(ConfigError, match=fragment):
        tag_from_row({**base, **row})


def test_address_column_alias():
    tag = tag_from_row({"name": "T", "address": "ns=2;i=1", "type": "dint"})
    assert tag.node_id == "ns=2;i=1" and tag.data_type is DataType.INT32


# ---- connessioni ---------------------------------------------------------------------
def test_connections_from_file_and_raw(config):
    specs = load_connections(config)
    assert [s.name for s in specs] == ["plc1", "caldaia"]
    assert specs[1].settings["endpoint"] == "opc.tcp://127.0.0.1:4841"
    raw = load_connections(config, raw=True)
    assert raw[1].settings["endpoint"].startswith("${PLC2_ENDPOINT")


def test_legacy_configuration_without_connections_file(cfg_dir):
    (cfg_dir / "connections.yaml").unlink()
    config = load(cfg_dir)
    assert [(s.name, s.driver) for s in load_connections(config)] == [("plc", "opcua")]
    registry = TagRegistry(replace(t, connection="") for t in TagRegistry.from_file(cfg_dir / "tags.csv"))
    source = build_source(registry, config)
    assert list(source.children) == ["plc"]
    assert source.children["plc"].config.endpoint == "opc.tcp://127.0.0.1:4840"


def test_check_and_save_connections(tmp_path):
    bad = [ConnectionSpec("a b"), ConnectionSpec("x", "modbus"), ConnectionSpec("y", "opcua", settings={"endpoint": "http://x"}),
           ConnectionSpec("z", settings={"poll_ms": 2})]
    problems = " | ".join(check_connections(bad))
    for fragment in ("'a b'", "modbus", "http://x", "poll_ms"):
        assert fragment in problems
    specs = [ConnectionSpec("plc1", "opcua", "linea", {"endpoint": "${EP:-opc.tcp://h:4840}", "poll_ms": 200, "username": ""})]
    path = save_connections(tmp_path / "connections.yaml", specs)
    text = path.read_text()
    assert "${EP:-opc.tcp://h:4840}" in text and "username" not in text and text.startswith("# Connessioni")
    with pytest.raises(ConfigError):
        save_connections(tmp_path / "c.yaml", bad)


def test_build_source_routes_tags_to_connections(cfg_dir):
    config = load(cfg_dir)
    source = build_source(load_registry_from(cfg_dir), config)
    assert isinstance(source, MultiTagSource) and list(source.children) == ["plc1", "caldaia"]
    plc1, caldaia = source.children["plc1"], source.children["caldaia"]
    assert isinstance(caldaia, OpcUaTagSource) and caldaia.config.endpoint.endswith(":4841")
    assert caldaia.config.publishing_interval_ms == 1000 and plc1.config.publishing_interval_ms == 500
    assert "Boiler_Temp" in caldaia.registry and "Boiler_Temp" not in plc1.registry
    assert source.connection_of("Tank_Level") == "plc1"
    assert plc1.poll_interval_ms("Tank_Level") == 250 and plc1.poll_interval_ms("Speed_Actual") == 500
    assert plc1.config.security.policy == "None"  # impostazioni comuni dalla sezione opcua


def load_registry_from(cfg_dir) -> TagRegistry:
    return TagRegistry.from_file(cfg_dir / "tags.csv")


def test_build_source_rejects_unknown_connection(cfg_dir):
    registry = TagRegistry([TagDefinition("A", "ns=2;i=1", DataType.BOOL, connection="fantasma")])
    with pytest.raises(ConfigError, match="fantasma"):
        build_source(registry, load(cfg_dir))


def test_source_override_uses_one_driver(cfg_dir):
    assert isinstance(build_source(load_registry_from(cfg_dir), load(cfg_dir), "mock"), MockTagSource)


def test_simulation_rules_filtered_per_connection(registry):
    subset = registry.subset(["Boiler_Temp", "Boiler_Setpoint", "Tank_Level"])
    rules = {"Boiler_Temp": {"kind": "follow", "source": "Boiler_Setpoint"}, "Motor_Running": {"kind": "follow", "source": "Motor_Start"},
             "Tank_Level": {"kind": "follow", "source": "Speed_Actual"}}
    assert simulation_for(subset, rules) == {"Boiler_Temp": rules["Boiler_Temp"]}


async def test_multi_source_with_mock_connections(cfg_dir):
    (cfg_dir / "connections.yaml").write_text(
        "connections:\n- {name: a, driver: mock, poll_ms: 20}\n- {name: b, driver: mock}\n", encoding="utf-8"
    )
    registry = TagRegistry(
        replace(t, connection="a" if t.connection == "plc1" else "b") for t in TagRegistry.from_file(cfg_dir / "tags.csv")
    )
    source = build_source(registry, load(cfg_dir))
    statuses: list[tuple[str, bool]] = []
    overall: list[bool] = []
    source.add_status_listener(lambda name, ok: statuses.append((name, ok)))
    source.add_connection_listener(overall.append)
    async with source:
        assert source.connected and source.states() == {"a": True, "b": True} and overall == [True]
        received = []
        source.subscribe("Boiler_Setpoint", received.append)
        await source.write_tag("Boiler_Setpoint", 65)
        assert received[-1].value == 65.0
        assert (await source.read_tag("Speed_Setpoint")).is_good
    assert ("a", True) in statuses and ("b", False) in statuses and overall[-1] is False


async def test_two_simulated_plcs_end_to_end(cfg_dir, free_port, monkeypatch):
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        second = s.getsockname()[1]
    monkeypatch.setenv("PLC_ENDPOINT", f"opc.tcp://127.0.0.1:{free_port}")
    monkeypatch.setenv("PLC2_ENDPOINT", f"opc.tcp://127.0.0.1:{second}")
    (cfg_dir / "connections.yaml").write_text(
        (cfg_dir / "connections.yaml").read_text().replace("poll_ms: 1000", "poll_ms: 100").replace("poll_ms: 500", "poll_ms: 100"),
        encoding="utf-8",
    )
    config = load(cfg_dir)
    registry = load_registry_from(cfg_dir)
    targets = simulated_endpoints(config, registry)
    assert [(name, len(tags)) for name, _url, tags in targets] == [("plc1", 10), ("caldaia", 5)]
    plcs = [SimulatedPlc(tags, url, animate=False) for _name, url, tags in targets]
    for plc in plcs:
        await plc.start()
    source = build_source(registry, config)
    try:
        await source.start()
        assert await source.wait_connected(10)
        await source.write_tag("Boiler_Setpoint", 72.5)
        assert await plcs[1].get_value("Boiler_Setpoint") == pytest.approx(72.5)
        await plcs[0].set_value("Tank_Level", 42.0)
        values = []
        source.subscribe("Tank_Level", values.append)
        source.subscribe("Temperature", values.append)  # poll 1000 ms: seconda subscription
        for _ in range(100):
            if any(v.name == "Tank_Level" and v.value == pytest.approx(42.0) for v in values):
                break
            await asyncio.sleep(0.05)
        assert any(v.name == "Tank_Level" and v.value == pytest.approx(42.0) for v in values)
        for _ in range(100):
            if len(source.children["plc1"]._subscriptions) == 2:
                break
            await asyncio.sleep(0.05)
        assert sorted(source.children["plc1"]._subscriptions) == [250.0, 1000.0]
    finally:
        await source.stop()
        for plc in plcs:
            await plc.stop()


def test_node_id_validation():
    assert validate_node_id('ns=3;s="DB_HMI"."Motor_Start"') == ""
    assert validate_node_id("ns=3;i=1001") == ""
    assert "non valido" in validate_node_id("ns=x;q=?")


# ---- configurazione modificabile -------------------------------------------------------------
def test_tag_configuration_validate_and_save(cfg_dir):
    tag_config = TagConfiguration(load(cfg_dir))
    tags, connections = tag_config.load()
    assert connections[0].settings["endpoint"].startswith("${PLC_ENDPOINT")  # non espansa
    assert tag_config.validate(tags, connections).ok
    broken = tags + [
        TagDefinition("Tank_Level", "ns=2;i=1", DataType.FLOAT),
        TagDefinition("Nuovo", "ns=x;q=?", DataType.FLOAT, connection="plc1"),
        TagDefinition("Orfano", "ns=2;i=2", DataType.BOOL, connection="nessuna"),
    ]
    result = tag_config.validate(broken, connections)
    assert not result.ok and set(result.tag_errors) == {"Tank_Level", "Nuovo", "Orfano"}
    with pytest.raises(ConfigError):
        tag_config.save(broken, connections)
    tags[0] = replace(tags[0], description="Marcia motore (modificato)")
    connections[1].settings["poll_ms"] = 2000
    tag_config.save(tags, connections)
    assert tag_config.registry().get("Motor_Start").description == "Marcia motore (modificato)"
    assert (cfg_dir / "tags.csv.bak").exists()
    reloaded = load_connections(load(cfg_dir), raw=True)
    assert reloaded[1].settings["poll_ms"] == 2000 and reloaded[0].settings["endpoint"].startswith("${PLC_ENDPOINT")


def test_yaml_logger_override_is_reported(cfg_dir):
    path = cfg_dir / "plant.yaml"
    path.write_text(path.read_text().replace("  # tags:\n", "  tags:\n    Tank_Level: { mode: on_change }\n  # x:\n"), encoding="utf-8")
    tag_config = TagConfiguration(load(cfg_dir))
    tags, connections = tag_config.load()
    assert any("Tank_Level" in w for w in tag_config.validate(tags, connections).warnings)


# ---- allarmi --------------------------------------------------------------------------------
T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def at(name, value, seconds=0, quality=Quality.GOOD):
    return TagValue(name, value, quality, T0 + timedelta(seconds=seconds))


def test_alarm_thresholds_with_hysteresis(registry):
    engine = AlarmEngine(registry.alarm_tags())
    assert engine.update(at("Tank_Level", 50)) == []
    events = engine.update(at("Tank_Level", 86, 1))
    assert [(e.kind, e.event) for e in events] == [("high", "raise")]
    assert engine.update(at("Tank_Level", 84, 2)) == []  # isteresi 2: resta attivo fino a 83
    assert [(e.kind, e.event) for e in engine.update(at("Tank_Level", 82.9, 3))] == [("high", "clear")]
    assert [(e.kind, e.event) for e in engine.update(at("Tank_Level", 10, 4))] == [("low", "raise")]
    alarm = engine.get("Tank_Level:low")
    assert alarm.active and not alarm.acked and alarm.condition == "< 15 %" and alarm.value == 10
    assert engine.update(at("Tank_Level", 99, 5, Quality.BAD)) == []  # qualità non GOOD ignorata


def test_alarm_bool_and_ack_lifecycle(registry):
    engine = AlarmEngine(registry.alarm_tags())
    engine.update(at("Alarm_Active", True))
    engine.update(at("Boiler_Fault", True))
    assert engine.active_count == 2 and engine.unacked_count == 2
    assert [e.event for e in engine.acknowledge("Alarm_Active:on")] == ["ack"]
    engine.update(at("Alarm_Active", False, 1))
    assert {a.key for a in engine.visible()} == {"Boiler_Fault:on"}  # rientrato e riconosciuto: sparisce
    engine.update(at("Boiler_Fault", False, 2))
    assert [a.key for a in engine.visible()] == ["Boiler_Fault:on"]  # rientrato ma da riconoscere
    assert len(engine.acknowledge()) == 1 and engine.visible() == []


def test_alarm_on_false_and_no_alarm_for_string():
    tags = [
        TagDefinition("Pressostato", "ns=2;i=1", DataType.BOOL, alarm=AlarmSpec(on=False)),
        TagDefinition("Messaggio", "ns=2;i=2", DataType.STRING, alarm=AlarmSpec(high=1)),
    ]
    engine = AlarmEngine(tags)
    assert engine.tag_names() == ["Pressostato"]
    assert engine.update(at("Pressostato", True)) == []
    assert [e.event for e in engine.update(at("Pressostato", False, 1))] == ["raise"]
