"""Tag calcolati: formule, sorgente `derived`, scrittura inversa, validazione ed editor."""

from __future__ import annotations

import asyncio
import re
import shutil

import pytest

from scada_core.config import ConfigFile
from scada_core.derived import DerivedTagSource, convert_result
from scada_core.errors import ConfigError, TagNotWritableError, TagValueError
from scada_core.formulas import (
    FormulaError,
    FormulaEvalError,
    check_derived_tags,
    find_cycles,
    parse_formula,
    parse_write_formula,
    validate_formula,
)
from scada_core.interfaces import BaseTagSource
from scada_core.models import DataType, Quality, TagDefinition, TagValue
from scada_core.multi_source import MultiTagSource
from scada_core.registry import TagRegistry, read_tag_file, write_tag_file
from scada_core.sources import build_source
from scada_core.tag_config import TagConfiguration

from .conftest import CONFIG_DIR


# ---- formule ------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "text, values, expected",
    [
        ("Raw * 0.1 + 2", {"Raw": 100}, 12.0),
        ("(F - 32) / 1.8", {"F": 212}, 100.0),
        ("scale(Raw, 0, 27648, 0, 100)", {"Raw": 13824}, 50.0),
        ("max(A, B, 3)", {"A": 1, "B": 2}, 3),
        ("A and not B", {"A": True, "B": False}, True),
        ('"Marcia" if M else "Ferma"', {"M": False}, "Ferma"),
        ("bit(W, 3)", {"W": 0b1000}, True),
        ("W & 0xFF", {"W": 0x1234}, 0x34),
        ("clamp(X, 0, 10)", {"X": 15}, 10),
        ("round(X, 1)", {"X": 1.26}, 1.3),
        ("1 < X <= 5", {"X": 5}, True),
        ('tag("Linea.Velocità") * 2', {"Linea.Velocità": 4}, 8),
        ("2 * pi", {}, pytest.approx(6.283185307)),
    ],
)
def test_formula_evaluation(text, values, expected):
    assert parse_formula(text).evaluate(values) == expected


def test_formula_dependencies():
    assert parse_formula('A + tag("B.c") * max(C, pi)').names == {"A", "B.c", "C"}


@pytest.mark.parametrize(
    "text, message",
    [
        ("", "vuota"),
        ("A +", "non valida"),
        ("__import__('os').system('x')", "non ammessa"),
        ("__import__('os')", "sconosciuta"),
        ("A.b", 'tag("A.b")'),
        ("open('f')", "sconosciuta"),
        ("[1, 2]", "non ammesso"),
        ("lambda: 1", "non ammesso"),
        ("max", "funzione"),
        ("A if B", "non valida"),
        ("A is None", "confronto"),
        ("max(A, key=B)", "con nome"),
        ("tag(A)", "virgolette"),
    ],
)
def test_formula_rejected(text, message):
    with pytest.raises(FormulaError, match=re.escape(message)):
        parse_formula(text)
    assert validate_formula(text)


@pytest.mark.parametrize("text, values", [("A / B", {"A": 1, "B": 0}), ("sqrt(A)", {"A": -1}), ("A", {}),
                                          ("A << 1000", {"A": 1})])
def test_formula_runtime_errors(text, values):
    with pytest.raises(FormulaEvalError):
        parse_formula(text).evaluate(values)


@pytest.mark.parametrize("text", ["10 ** 1000000", "10 ** 10 ** 10"])
def test_large_integer_power_does_not_hang(text):
    with pytest.raises(FormulaEvalError):  # calcolato in virgola mobile: overflow invece di un blocco
        parse_formula(text).evaluate({})


def test_write_formula():
    write = parse_write_formula("Raw = (value - 2) / 0.1")
    assert write.target == "Raw" and write.formula.evaluate({"value": 12}) == pytest.approx(100)
    assert parse_write_formula('tag("A.b") = value * Gain').target == "A.b"
    assert parse_write_formula('tag("A.b") = value * Gain').tag_names == {"Gain"}
    for bad in ("Raw == value", "value * 2", "Raw = 5", "= value"):
        with pytest.raises(FormulaError):
            parse_write_formula(bad)


@pytest.mark.parametrize(
    "data_type, raw, expected",
    [(DataType.INT16, 12.6, 13), (DataType.BOOL, 2, True), (DataType.BOOL, 0.0, False),
     (DataType.FLOAT, 3, 3.0), (DataType.STRING, 1.5, "1.5")],
)
def test_convert_result(data_type, raw, expected):
    assert convert_result(data_type, raw) == expected


def test_convert_result_rejects_out_of_range_and_text():
    with pytest.raises(TagValueError):
        convert_result(DataType.BYTE, 300.0)
    with pytest.raises(TagValueError):
        convert_result(DataType.FLOAT, "abc")


# ---- validazione ----------------------------------------------------------------------------
def _tag(name, node_id="x", data_type=DataType.FLOAT, connection="plc", **kwargs):
    return TagDefinition(name, node_id, data_type, connection=connection, **kwargs)


def test_check_derived_tags():
    tags = [
        _tag("Raw", writable=True),
        _tag("RO"),
        _tag("Ok", "Raw * 2", connection="calc", writable=True, write_formula="Raw = value / 2"),
        _tag("Missing", "Nope + 1", connection="calc"),
        _tag("Self", "Self + 1", connection="calc"),
        _tag("A", "B + 1", connection="calc"),
        _tag("B", "A + 1", connection="calc"),
        _tag("NoWrite", "Raw", connection="calc", writable=True),
        _tag("ToRO", "RO", connection="calc", writable=True, write_formula="RO = value"),
        _tag("NotTicked", "Raw", connection="calc", write_formula="Raw = value"),
        _tag("Plain", write_formula="Raw = value"),
    ]
    problems = check_derived_tags(tags, ["calc"])
    assert "Ok" not in problems and "Raw" not in problems
    assert "inesistenti: Nope" in problems["Missing"][0]
    assert any("stesso" in p for p in problems["Self"])
    assert any("circolare" in p for p in problems["A"]) and any("circolare" in p for p in problems["B"])
    assert "richiede la formula di scrittura" in problems["NoWrite"][0]
    assert "non è scrivibile" in problems["ToRO"][0]
    assert "spuntare" in problems["NotTicked"][0]
    assert "solo per i tag" in problems["Plain"][0]


def test_find_cycles_ignores_plain_tags():
    assert find_cycles({"A": {"B", "X"}, "B": {"C"}, "C": {"A"}, "D": {"A"}}) == ["A", "B", "C"]
    assert find_cycles({"A": {"X"}, "B": {"A"}}) == []


def test_registry_round_trip_keeps_write_formula(tmp_path):
    tags = [_tag("Raw", writable=True),
            _tag("Lvl", "scale(Raw, 0, 27648, 0, 100)", connection="calc", writable=True,
                 write_formula="Raw = value * 276.48")]
    for suffix in (".csv", ".xlsx"):
        path = write_tag_file(tags, tmp_path / f"tags{suffix}")
        loaded = read_tag_file(path)
        assert loaded[1].node_id == "scale(Raw, 0, 27648, 0, 100)"
        assert loaded[1].write_formula == "Raw = value * 276.48" and "write_formula" not in loaded[1].extra


# ---- sorgente ---------------------------------------------------------------------------------
class FakeSource(BaseTagSource):
    """Sorgente controllata dal test: i valori si impostano con `push`."""

    def __init__(self, registry):
        super().__init__(registry)
        self.written: list[tuple[str, object]] = []

    async def start(self):
        self._set_connected(True)

    async def stop(self):
        self._set_connected(False)

    async def read_tag(self, name):
        return self._cache.get(name) or TagValue.bad(name, "mai letto")

    async def write_tag(self, name, value):
        definition, value = self._validate_write(name, value)
        self.written.append((name, value))
        self.push(name, value)

    def push(self, name, value, quality=Quality.GOOD, status=""):
        self._dispatch(TagValue(name, value, quality, status=status))


def _plant():
    registry = TagRegistry([
        _tag("Raw", data_type=DataType.INT16, writable=True),
        _tag("Gain"),
        _tag("Lvl", "Raw * Gain + 2", connection="calc", writable=True, write_formula="Raw = (value - 2) / Gain"),
        _tag("Twice", "Lvl * 2", DataType.INT32, connection="calc"),
        _tag("Ratio", "Lvl / Raw", connection="calc"),
        _tag("Const", "6 * 7", DataType.INT16, connection="calc"),
    ])
    plc = FakeSource(registry.subset(["Raw", "Gain"]))
    calc = DerivedTagSource(registry.subset(["Lvl", "Twice", "Ratio", "Const"]))
    multi = MultiTagSource(registry, {"plc": plc, "calc": calc})
    calc.bind(multi)
    return multi, plc, calc


async def test_derived_values_follow_inputs():
    multi, plc, _ = _plant()
    seen: list[TagValue] = []
    multi.subscribe("Twice", seen.append)
    await multi.start()
    assert multi.last_value("Const").value == 42
    assert multi.last_value("Lvl") is None  # mancano ancora i valori
    plc.push("Raw", 100)
    plc.push("Gain", 0.1)
    assert multi.last_value("Lvl").value == pytest.approx(12.0)
    assert seen[-1].value == 24 and seen[-1].is_good
    plc.push("Gain", 0.1)  # stesso valore: nessuna nuova notifica
    assert len(seen) == 1
    await multi.stop()


async def test_bad_and_uncertain_quality_propagate():
    multi, plc, _ = _plant()
    await multi.start()
    plc.push("Raw", 100)
    plc.push("Gain", 0.1)
    plc.push("Raw", 100, Quality.UNCERTAIN)
    assert multi.last_value("Twice").quality is Quality.UNCERTAIN
    plc.push("Raw", None, Quality.BAD, "Connessione assente")
    lvl = multi.last_value("Lvl")
    assert lvl.quality is Quality.BAD and "Raw: Connessione assente" in lvl.status
    assert lvl.value == pytest.approx(12.0)  # resta l'ultimo valore noto
    plc.push("Raw", 0)
    ratio = multi.last_value("Ratio")
    assert ratio.quality is Quality.BAD and "divisione per zero" in ratio.status
    await multi.stop()


async def test_write_through_inverse_formula():
    multi, plc, _ = _plant()
    await multi.start()
    plc.push("Raw", 100)
    plc.push("Gain", 0.1)
    await multi.write_tag("Lvl", 52.5)
    assert plc.written == [("Raw", 505)]
    assert multi.last_value("Lvl").value == pytest.approx(52.5)
    with pytest.raises(TagNotWritableError):
        await multi.write_tag("Twice", 3)
    with pytest.raises(TagValueError):
        await multi.write_tag("Lvl", 1e9)  # fuori dal range del tag Int destinazione
    plc.push("Gain", 0.0)
    with pytest.raises(TagValueError, match="divisione per zero"):
        await multi.write_tag("Lvl", 10)
    await multi.stop()


async def test_read_tag_computes_on_demand():
    multi, plc, _ = _plant()
    await multi.start()
    plc.push("Raw", 10)
    plc.push("Gain", 2.0)
    assert (await multi.read_tag("Twice")).value == 44
    await multi.stop()


def test_unbound_source_refuses_to_start():
    calc = DerivedTagSource(TagRegistry([_tag("A", "1 + 1", connection="calc")]))
    with pytest.raises(ConfigError):
        asyncio.run(calc.start())


# ---- configurazione completa -------------------------------------------------------------------
@pytest.fixture
def cfg_dir(tmp_path):
    target = tmp_path / "cfg"
    shutil.copytree(CONFIG_DIR, target)
    with (target / "connections.yaml").open("a", encoding="utf-8") as handle:
        handle.write("- name: calcolati\n  driver: derived\n")
    tags = read_tag_file(target / "tags.csv") + [
        _tag("Temperature_F", "Temperature * 1.8 + 32", connection="calcolati"),
        _tag("Boiler_Setpoint_F", "Boiler_Setpoint * 1.8 + 32", connection="calcolati", writable=True,
             write_formula="Boiler_Setpoint = (value - 32) / 1.8"),
        _tag("Boiler_Status", '"Blocco" if Boiler_Fault else "Pronta"', DataType.STRING, connection="calcolati"),
    ]
    write_tag_file(tags, target / "tags.csv", backup=False)
    return target


@pytest.mark.parametrize("kind", [None, "mock"])
async def test_build_source_in_demo(cfg_dir, kind):
    config = ConfigFile.load(cfg_dir / "plant.yaml")
    registry = TagRegistry.from_file(config.tags_file)
    source = build_source(registry, config, kind, plc_allowed=False)
    got = asyncio.Event()
    source.subscribe("Temperature_F", lambda v: got.set() if v.is_good else None)
    source.subscribe("Boiler_Setpoint", lambda v: None)
    await source.start()
    try:
        await asyncio.wait_for(got.wait(), 3)
        temperature = source.last_value("Temperature").value
        assert source.last_value("Temperature_F").value == pytest.approx(temperature * 1.8 + 32, abs=0.5)
        await source.write_tag("Boiler_Setpoint_F", 158)
        await asyncio.sleep(0.5)
        assert source.last_value("Boiler_Setpoint").value == pytest.approx(70)
    finally:
        await source.stop()


def test_build_source_rejects_missing_tags_and_cycles(cfg_dir):
    config = ConfigFile.load(cfg_dir / "plant.yaml")
    base = read_tag_file(cfg_dir / "tags.csv")
    for extra, message in (([_tag("X", "Nope * 2", connection="calcolati")], "inesistenti"),
                           ([_tag("X", "Y", connection="calcolati"), _tag("Y", "X", connection="calcolati")], "circolare")):
        with pytest.raises(ConfigError, match=message):
            build_source(TagRegistry(base + extra), config, None, plc_allowed=False)


def test_tag_configuration_validates_formulas(cfg_dir):
    tag_config = TagConfiguration(ConfigFile.load(cfg_dir / "plant.yaml"))
    tags, connections = tag_config.load()
    assert tag_config.validate(tags, connections).ok
    tags.append(_tag("Bad", "Temperature +", connection="calcolati"))
    tags.append(_tag("Ghost", "Nope", connection="calcolati"))
    result = tag_config.validate(tags, connections)
    assert "formula non valida" in result.tag_errors["Bad"][0]
    assert "inesistenti: Nope" in result.tag_errors["Ghost"][0]


# ---- editor dei tag -------------------------------------------------------------------------------
def test_tag_editor_shows_formula_fields(qapp, cfg_dir):
    pytest.importorskip("PySide6")
    from hmi.tag_manager import TagManagerDialog

    dialog = TagManagerDialog(TagConfiguration(ConfigFile.load(cfg_dir / "plant.yaml")))
    try:
        assert dialog.tag_errors == {}
        form = dialog.form

        def select(name):
            dialog.table.clearSelection()
            dialog.table.selectRow(next(i for i, t in enumerate(dialog.tags) if t.name == name))

        select("Boiler_Setpoint_F")
        assert form.plc_box.title() == "Calcolo" and form.address_label.text() == "Formula"
        assert form.plc_form.isRowVisible(form.write_edit) and not form.plc_form.isRowVisible(form.poll_spin)
        assert form.write_edit.text() == "Boiler_Setpoint = (value - 32) / 1.8"
        form.write_edit.setText("Boiler_Setpoint = 5")
        form.write_edit.textEdited.emit("Boiler_Setpoint = 5")
        row = next(i for i, t in enumerate(dialog.tags) if t.name == "Boiler_Setpoint_F")
        assert any("value" in p for p in dialog.tag_errors[row])
        select("Tank_Level")
        assert form.plc_box.title() == "Indirizzo nel PLC" and not form.plc_form.isRowVisible(form.write_edit)
        assert form.build().write_formula == ""
    finally:
        dialog._dirty = False
        dialog.close()
