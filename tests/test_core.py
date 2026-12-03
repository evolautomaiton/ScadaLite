from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from scada_core.config import ConfigFile, expand_env
from scada_core.errors import ConfigError, TagValueError, UnknownTagError
from scada_core.models import DataType, TagValue, coerce_value
from scada_core.registry import TagRegistry


@pytest.mark.parametrize(
    "text, expected",
    [("Bool", DataType.BOOL), ("REAL", DataType.FLOAT), ("int", DataType.INT16), ("DInt", DataType.INT32),
     ("LReal", DataType.DOUBLE), ("Int32", DataType.INT32), ("word", DataType.UINT16)],
)
def test_data_type_aliases(text, expected):
    assert DataType.parse(text) is expected


def test_data_type_unknown():
    with pytest.raises(TagValueError):
        DataType.parse("Quaternion")


@pytest.mark.parametrize(
    "dt, raw, expected",
    [(DataType.BOOL, "true", True), (DataType.BOOL, "0", False), (DataType.BOOL, "sì", True), (DataType.BOOL, 1, True),
     (DataType.INT16, "42", 42), (DataType.INT16, 7.0, 7), (DataType.INT16, True, 1),
     (DataType.FLOAT, "3,5", 3.5), (DataType.DOUBLE, 2, 2.0), (DataType.STRING, 12, "12")],
)
def test_coerce_ok(dt, raw, expected):
    value = coerce_value(dt, raw)
    assert value == expected and type(value) is type(expected)


@pytest.mark.parametrize(
    "dt, raw",
    [(DataType.BOOL, "forse"), (DataType.BOOL, 2), (DataType.INT16, 40000), (DataType.UINT16, -1),
     (DataType.INT16, 1.5), (DataType.INT32, "abc"), (DataType.FLOAT, float("nan")), (DataType.FLOAT, 1e39)],
)
def test_coerce_rejects(dt, raw):
    with pytest.raises(TagValueError):
        coerce_value(dt, raw)


def test_tag_value_timestamp_is_utc():
    naive = TagValue("x", 1, timestamp=datetime(2026, 1, 1, 12, 0))
    assert naive.timestamp.tzinfo is timezone.utc
    rome = timezone(timedelta(hours=1))
    aware = TagValue("x", 1, timestamp=datetime(2026, 1, 1, 13, 0, tzinfo=rome))
    assert aware.timestamp == naive.timestamp and aware.timestamp.tzinfo is timezone.utc


def test_registry_from_example_csv(registry):
    start = registry.get("Motor_Start")
    assert start.writable and start.data_type is DataType.BOOL
    assert start.node_id == 'ns=3;s="DB_HMI"."Motor_Start"'
    assert registry.get("Speed_Actual").extra == {"unit": "rpm"}
    assert not registry.get("Tank_Level").writable
    with pytest.raises(UnknownTagError):
        registry.get("Nope")


def test_registry_semicolon_csv(tmp_path):
    path = tmp_path / "tags.csv"
    path.write_text('name;node_id;data_type;writable\nA;"ns=3;s=""DB"".""A""";Int;sì\n', encoding="utf-8")
    tag = TagRegistry.from_file(path).get("A")
    assert tag.node_id == 'ns=3;s="DB"."A"' and tag.writable and tag.data_type is DataType.INT16


def test_registry_xlsx(tmp_path, registry):
    path = tmp_path / "tags.xlsx"
    pd.DataFrame(
        [{"name": t.name, "node_id": t.node_id, "data_type": t.data_type.value, "writable": t.writable, "description": t.description}
         for t in registry]
    ).to_excel(path, index=False)
    loaded = TagRegistry.from_file(path)
    assert loaded.names() == registry.names()
    assert loaded.get("Speed_Setpoint").writable


def test_registry_reports_all_errors(tmp_path):
    path = tmp_path / "tags.csv"
    path.write_text("name,node_id,data_type,writable\nA,ns=2;i=1,Bool,true\nA,ns=2;i=2,Bool,false\nB,,Real,no\nC,ns=2;i=3,Blob,no\nD,ns=2;i=4,Int,boh\n")
    with pytest.raises(ConfigError) as info:
        TagRegistry.from_file(path)
    message = str(info.value)
    for fragment in ("riga 3", "riga 4", "riga 5", "riga 6"):
        assert fragment in message


def test_registry_missing_columns(tmp_path):
    path = tmp_path / "tags.csv"
    path.write_text("name,data_type\nA,Bool\n")
    with pytest.raises(ConfigError, match="node_id"):
        TagRegistry.from_file(path)


def test_env_expansion(monkeypatch):
    monkeypatch.setenv("PLC_HOST", "10.0.0.5")
    monkeypatch.delenv("MISSING_VAR", raising=False)
    assert expand_env({"a": "opc.tcp://${PLC_HOST}:4840", "b": ["${MISSING_VAR:-x}"]}) == {"a": "opc.tcp://10.0.0.5:4840", "b": ["x"]}
    with pytest.raises(ConfigError):
        expand_env("${MISSING_VAR}")


def test_config_resolves_relative_paths(config):
    assert config.tags_file == (config.base_dir / "tags.csv").resolve()
    assert config.tags_file.exists()


def test_config_example_loads(config):
    assert config.section("opcua")["endpoint"].startswith("opc.tcp://")
