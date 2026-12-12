"""Ricette: definizione nel progetto, file salvati, salvataggio e caricamento da pulsante e macro."""

from __future__ import annotations

import json

import pytest

from scada_core.models import Quality, TagValue

from .conftest import CONFIG_DIR

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from hmi.macro_engine import MacroEngine  # noqa: E402
from hmi.macros import MacroSpec  # noqa: E402
from hmi.main_window import MainWindow  # noqa: E402
from hmi.project import HmiProject  # noqa: E402
from hmi.recipe_ui import LoadRecipeDialog, RecipeEditorDialog, SaveRecipeDialog  # noqa: E402
from hmi.recipes import (  # noqa: E402
    RecipeData,
    RecipeError,
    RecipeSpec,
    RecipeStore,
    clean_name,
    collect_values,
    prepare_writes,
)
from hmi.tag_bus import TagBus  # noqa: E402

RECIPE = RecipeSpec("formato", "Formato", ["Speed_Setpoint", "Recipe_Number"])


class Recorder:
    def __init__(self):
        self.writes = []

    def __call__(self, name, value):
        self.writes.append((name, value))


@pytest.fixture
def bus(qapp):
    return TagBus(Recorder())


def publish(bus, name, value, quality=Quality.GOOD):
    bus.publish(TagValue(name, value, quality))
    QApplication.processEvents()


# ---- nucleo -----------------------------------------------------------------------------------
def test_clean_name():
    assert clean_name("  Vasetto 250 g ") == "Vasetto 250 g"
    assert clean_name("A/B:C?") == "A_B_C_"
    for bad in ("", "   ", "CON", "..."):
        with pytest.raises(RecipeError):
            clean_name(bad)


def test_store_roundtrip(tmp_path):
    store = RecipeStore(tmp_path / "ricette")
    assert store.list(RECIPE) == []
    store.save(RECIPE, "Vasetto 250 g", {"Speed_Setpoint": 1500.5, "Recipe_Number": 3})
    store.save(RECIPE, "Vasetto 500 g", {"Speed_Setpoint": 900.0, "Recipe_Number": 4})
    path = tmp_path / "ricette" / "formato" / "Vasetto 250 g.json"
    assert json.loads(path.read_text(encoding="utf-8"))["values"] == {"Speed_Setpoint": 1500.5, "Recipe_Number": 3}
    assert {d.name for d in store.list(RECIPE)} == {"Vasetto 250 g", "Vasetto 500 g"}
    assert store.load(RECIPE, "Vasetto 500 g").values["Recipe_Number"] == 4
    path.rename(path.with_name("copiato.json"))                # rinominato a mano: si trova per nome interno
    assert store.load(RECIPE, "Vasetto 250 g").values["Recipe_Number"] == 3
    (tmp_path / "ricette" / "formato" / "rotto.json").write_text("{", encoding="utf-8")
    assert len(store.list(RECIPE)) == 2                         # il file illeggibile si salta
    store.delete(RECIPE, "Vasetto 500 g")
    with pytest.raises(RecipeError):
        store.load(RECIPE, "Vasetto 500 g")


def test_collect_and_prepare(registry, bus):
    publish(bus, "Speed_Setpoint", 1200.0)
    publish(bus, "Recipe_Number", 7, Quality.BAD)
    values, missing = collect_values(RECIPE, bus.last_value)
    assert values == {"Speed_Setpoint": 1200.0} and missing == ["Recipe_Number"]

    recipe = RecipeSpec("r", "R", ["Speed_Setpoint", "Recipe_Number", "Tank_Level", "Boiler_Setpoint"])
    data = RecipeData("r", "x", {"Speed_Setpoint": "1500", "Recipe_Number": "abc", "Tank_Level": 3, "Extra": 1})
    writes, problems = prepare_writes(recipe, data, registry)
    assert writes == [("Speed_Setpoint", 1500.0)]
    assert any("Recipe_Number" in p for p in problems)          # valore non valido per un Int
    assert any("Tank_Level" in p and "scrivibile" in p for p in problems)
    assert any("Boiler_Setpoint" in p and "non presente nel file" in p for p in problems)


def test_project_roundtrip_and_validation(registry):
    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    assert project.recipe("formato").tags == ["Speed_Setpoint", "Recipe_Number"]
    assert {"Speed_Setpoint", "Recipe_Number"} <= project.tag_names()
    again = HmiProject.from_dict(project.to_dict())
    assert [r.to_dict() for r in again.recipes] == [r.to_dict() for r in project.recipes]
    assert set(project.recipe_users("formato")) == {"pulsante btn_ricetta_salva", "pulsante btn_ricetta_carica"}

    project.recipes[0].tags.append("Nonesiste")
    project.rename_tags({"Speed_Setpoint": "Velocita_Set"})
    assert project.recipes[0].tags[0] == "Velocita_Set"
    assert "ricetta Formato: tag 'Nonesiste' non presente nella tabella tag" in project.validate(registry, ["recipe_button"])


# ---- esercizio ---------------------------------------------------------------------------------
@pytest.fixture
def window(bus, registry, tmp_path):
    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    project.path = tmp_path / "config" / "hmi_project.json"
    project.path.parent.mkdir()
    return MainWindow(bus, registry, project)


def test_save_and_load_by_name(window, bus):
    publish(bus, "Speed_Setpoint", 1500.0)
    publish(bus, "Recipe_Number", 3)
    assert window.run_recipe("save", "formato", "Turno A", interactive=False) == ""
    saved = window.recipe_store.load("formato", "Turno A")
    assert saved.path.parent == window.project.path.parent / "ricette" / "formato"
    assert saved.values == {"Speed_Setpoint": 1500.0, "Recipe_Number": 3}

    publish(bus, "Speed_Setpoint", 10.0)
    bus._writer.writes.clear()
    assert window.run_recipe("load", "formato", "Turno A", interactive=False) == ""
    assert bus._writer.writes == [("Speed_Setpoint", 1500.0), ("Recipe_Number", 3)]
    assert "non trovata" in window.run_recipe("load", "formato", "Inesistente", interactive=False)
    assert "inesistente" in window.run_recipe("load", "boh", "x", interactive=False)


def test_save_without_values_fails(window):
    message = window.run_recipe("save", "formato", "Vuota", interactive=False)
    assert "nessun tag" in message and not window.recipe_store.exists("formato", "Vuota")


def test_buttons_open_dialogs(window, bus, monkeypatch):
    publish(bus, "Speed_Setpoint", 800.0)
    publish(bus, "Recipe_Number", 2)
    canvas = next(c for c in window.canvases if c.page.id == "serbatoio")
    save_button = next(w for w in canvas.widgets if w.spec.id == "btn_ricetta_salva")
    load_button = next(w for w in canvas.widgets if w.spec.id == "btn_ricetta_carica")
    assert save_button.button.text() == "Salva Formato" and not save_button.config_problem()
    assert load_button.button.text() == "Carica Formato"

    def fake_save_exec(dialog):
        assert dialog.name_combo.count() == 1          # nessun nome salvato finora
        dialog.chosen_name = "Da pulsante"
        return SaveRecipeDialog.DialogCode.Accepted

    monkeypatch.setattr(SaveRecipeDialog, "exec", fake_save_exec)
    save_button.button.click()
    assert window.recipe_store.load("formato", "Da pulsante").values == {"Speed_Setpoint": 800.0, "Recipe_Number": 2}

    publish(bus, "Speed_Setpoint", 1.0)
    shown = {}

    def fake_load_exec(dialog):
        shown["rows"] = dialog.table.rowCount()
        shown["changed"] = dialog.table.item(0, 1).foreground().color().name()
        dialog.chosen = dialog.current
        return LoadRecipeDialog.DialogCode.Accepted

    monkeypatch.setattr(LoadRecipeDialog, "exec", fake_load_exec)
    bus._writer.writes.clear()
    load_button.button.click()
    assert shown == {"rows": 2, "changed": "#e67e22"}           # velocità diversa da quella attuale
    assert bus._writer.writes == [("Speed_Setpoint", 800.0), ("Recipe_Number", 2)]


def test_cancelled_dialog_returns_none(window, monkeypatch):
    monkeypatch.setattr(LoadRecipeDialog, "exec", lambda _d: LoadRecipeDialog.DialogCode.Rejected)
    assert window.run_recipe("load", "formato") is None


def test_macro_steps(bus, registry, tmp_path):
    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    calls = []

    def action(kind, recipe, name):
        calls.append((kind, recipe, name))
        return {"Turno A": "", "Errore": "file mancante", "": None}[name]

    engine = MacroEngine(bus, registry, project, lambda _p: True, recipe_action=action)
    finished = []
    engine.finished.connect(lambda mid, ok, err: finished.append((mid, ok, err)))
    steps = [{"do": "recipe_save", "recipe": "formato", "name": "Turno A"},
             {"do": "recipe_load", "recipe": "formato", "name": "Turno A"},
             {"do": "message", "text": "fatto"}]
    engine.run_spec(MacroSpec("m1", "M1", steps))
    assert calls == [("save", "formato", "Turno A"), ("load", "formato", "Turno A")] and finished[-1] == ("m1", True, "")
    engine.run_spec(MacroSpec("m2", "M2", [{"do": "recipe_load", "recipe": "formato", "name": "Errore"}]))
    assert finished[-1][1] is False and "file mancante" in finished[-1][2]
    engine.run_spec(MacroSpec("m3", "M3", [{"do": "recipe_load", "recipe": "formato"}, {"do": "message", "text": "x"}]))
    assert finished[-1] == ("m3", True, "")                     # annullata dall'operatore: fine senza errore

    macro = MacroSpec.from_dict({"id": "m", "steps": [{"do": "recipe_save", "recipe": "boh"}]}, "test")
    assert any("ricetta 'boh' inesistente" in p for p in macro.problems(registry, set(), {"m"}, set(), {"formato"}))
    assert macro.used_recipes() == ["boh"]


def test_recipe_editor(window, registry):
    dialog = RecipeEditorDialog(window.project, registry, window.recipe_store)
    assert dialog.recipe_list.count() == 1
    recipe = dialog.new_recipe("Caldaia inverno")
    assert recipe.id == "caldaia_inverno"
    dialog.filter_edit.setText("caldaia")
    visible = [dialog.tag_list.item(i) for i in range(dialog.tag_list.count()) if not dialog.tag_list.item(i).isHidden()]
    assert visible and all("caldaia" in item.text().lower() for item in visible)
    dialog._check_visible(True)
    assert "Boiler_Setpoint" in recipe.tags and "Speed_Setpoint" not in recipe.tags
    dialog.accept()
    assert [r.id for r in dialog.result_recipes] == ["formato", "caldaia_inverno"]

    window.set_edit_mode(True)
    import hmi.main_window as mw

    class Fake:
        DialogCode = RecipeEditorDialog.DialogCode

        def __init__(self, *_a, **_k):
            self.result_recipes = dialog.result_recipes

        def exec(self):
            return RecipeEditorDialog.DialogCode.Accepted

    mw_editor = mw.RecipeEditorDialog
    mw.RecipeEditorDialog = Fake
    try:
        assert window.open_recipe_editor() and window.dirty
    finally:
        mw.RecipeEditorDialog = mw_editor
    assert window.project.recipe("caldaia_inverno") is not None
