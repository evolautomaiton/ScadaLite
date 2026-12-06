"""Finestre pop-up parametriche: segnaposto, modello, macro e finestre dell'HMI."""

from __future__ import annotations

import pytest

from hmi.params import clean_params, is_param_ref, param_names, params_key, substitute

from .conftest import CONFIG_DIR

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from hmi.macros import MacroSpec, describe_step  # noqa: E402
from hmi.project import HmiProject  # noqa: E402
from hmi.widgets import WIDGET_TYPES  # noqa: E402

from hmi.tag_bus import TagBus  # noqa: E402

from .test_hmi import Recorder, process_until, publish  # noqa: E402

MOTOR_1 = {"start": "Motor_Start", "run": "Motor_Running", "nome": "1"}
MOTOR_2 = {"start": "Reset_Alarm", "run": "Alarm_Active", "nome": "2"}


def popup_project() -> HmiProject:
    """Progetto d'esempio più una pop-up «Motore {nome}» e le macro che la usano."""
    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    data = project.to_dict()
    data["pages"].append({
        "id": "motore_popup", "title": "Motore {nome}", "popup": True, "width": 300, "height": 200,
        "on_open": "popup_aperta",
        "widgets": [
            {"id": "pp_led", "type": "led", "tag": "{run}", "x": 10, "y": 10, "width": 120, "height": 40, "label": "Marcia {nome}"},
            {"id": "pp_start", "type": "macro_button", "x": 10, "y": 60, "width": 120, "height": 40, "props": {"macro": "marcia"}},
            {"id": "pp_close", "type": "macro_button", "x": 150, "y": 60, "width": 120, "height": 40, "props": {"macro": "chiudi"}},
            {"id": "pp_text", "type": "text", "x": 10, "y": 110, "width": 200, "height": 30, "props": {"text": "Motore {nome}: {value}"}},
        ],
    })
    data["macros"] += [
        {"id": "marcia", "name": "Marcia", "steps": [{"do": "pulse", "tag": "{start}", "ms": 100}]},
        {"id": "chiudi", "name": "Chiudi", "steps": [{"do": "message", "text": "chiudo {nome}"}, {"do": "close_popup"}]},
        {"id": "popup_aperta", "name": "Aperta", "steps": [{"do": "message", "text": "aperta {nome}"}]},
        {"id": "apri_m1", "name": "Apri M1", "steps": [{"do": "popup", "page": "motore_popup", "params": MOTOR_1}]},
        {"id": "apri_m2", "name": "Apri M2", "steps": [{"do": "popup", "page": "motore_popup", "params": MOTOR_2}]},
    ]
    return HmiProject.from_dict(data)


@pytest.fixture
def bus(qapp):
    return TagBus(Recorder())


# ---- segnaposto --------------------------------------------------------------------------
def test_params_helpers():
    assert param_names({"tag": "{m}_Start", "list": ["{a}", {"x": "{m} {b}"}], "t": "{value} {unit}"}) == ["m", "a", "b"]
    assert is_param_ref("{start}") and is_param_ref("M{n}_On") and not is_param_ref("{value}") and not is_param_ref("Motor")
    assert substitute({"tag": "{m}_Start", "text": "{value} {altro}", "n": 3}, {"m": "M1"}) == {"tag": "M1_Start", "text": "{value} {altro}", "n": 3}
    assert clean_params({"start": "X", "bad name": "y", "value": "z", "n": 2, "e": None}) == {"start": "X", "n": "2", "e": ""}
    assert params_key({"b": 1, "a": "x"}) == "a=x&b=1" and params_key({}) == ""


# ---- modello -----------------------------------------------------------------------------
def test_popup_model_tags_and_validation(registry, tmp_path):
    project = popup_project()
    page = project.page("motore_popup")
    assert page.popup and project.popup_ids() == {"motore_popup"}
    assert project.page_params(page) == ["nome", "run", "start"]
    assert HmiProject.load(project.save(tmp_path / "p.json")).to_dict() == project.to_dict()
    # i tag passati alle pop-up si seguono, i segnaposto no
    names = project.tag_names()
    assert {"Motor_Start", "Motor_Running", "Reset_Alarm", "Alarm_Active"} <= names
    assert not any(is_param_ref(n) for n in names)
    assert project.validate(registry, WIDGET_TYPES) == []
    assert describe_step({"do": "popup", "page": "motore_popup", "params": {"nome": "1"}}) == "apri pop-up motore_popup (nome=1)"
    assert "macro Apri M1 (parametro pop-up)" in project.widgets_using("Motor_Start")
    # rinominare un tag aggiorna anche i parametri passati
    project.rename_tags({"Motor_Start": "M1_Marcia"})
    assert project.macro("apri_m1").steps[0]["params"]["start"] == "M1_Marcia"

    project.macros.append(MacroSpec.from_dict({"id": "rotta", "steps": [
        {"do": "popup", "page": "motore_popup", "params": {"start": "Ghost", "nome": "x"}},
        {"do": "popup", "page": "trend"}]}, "t"))
    project.page("serbatoio").widgets[0].tag = "{orfano}"
    problems = " | ".join(project.validate(registry, WIDGET_TYPES))
    for text in ("senza i parametri run", "tag 'Ghost'", "'trend' non è una finestra pop-up", "pagina serbatoio: usa i parametri {orfano}"):
        assert text in problems


# ---- macro -------------------------------------------------------------------------------
def test_macro_engine_params_and_popup_steps(bus, registry):
    from hmi.macro_engine import MacroEngine

    project = popup_project()
    opened, closed = [], []
    engine = MacroEngine(bus, registry, project, lambda _p: True,
                         open_popup=lambda page, params, src: opened.append((page, params, src)) or page == "motore_popup",
                         close_popup=closed.append)
    messages = []
    engine.message.connect(lambda text, error: messages.append((text, error)))
    writes = bus._writer.writes
    # la stessa macro gira insieme per due motori: conta macro + parametri
    assert engine.run("marcia", "test", MOTOR_1, origin="pp1") and engine.run("marcia", "test", MOTOR_2, origin="pp2")
    assert not engine.run("marcia", "test", MOTOR_1)          # già in corso con gli stessi parametri
    assert engine.is_running("marcia", MOTOR_1) and not engine.is_running("marcia")
    assert ("Motor_Start", True) in writes and ("Reset_Alarm", True) in writes
    process_until(lambda: not engine.runs)
    assert ("Motor_Start", False) in writes and ("Reset_Alarm", False) in writes

    engine.run("chiudi", "test", MOTOR_2, origin="pp2")
    assert ("chiudo 2", False) in messages and closed == ["pp2"]
    engine.run("apri_m1")
    assert opened == [("motore_popup", MOTOR_1, "Apri M1")]
    engine.run("marcia")                                      # senza parametri: errore chiaro
    assert any("parametro {start} non passato" in text for text, error in messages if error)
    engine.run_spec(MacroSpec.from_dict({"id": "x", "steps": [{"do": "popup", "page": "nessuna"}]}, "t"))
    assert any("pop-up 'nessuna' inesistente" in text for text, _e in messages)


# ---- finestre ----------------------------------------------------------------------------
@pytest.fixture
def window(bus, registry, tmp_path):
    from hmi.main_window import MainWindow

    project = popup_project()
    project.path = tmp_path / "p.json"
    subscribed = []
    win = MainWindow(bus, registry, project, subscribe_tags=lambda names: subscribed.append(set(names)))
    win.subscribed = subscribed
    win.show()
    yield win
    win._dirty = False
    win.close()


def test_popup_tab_only_in_edit_mode(window):
    index = next(i for i, c in enumerate(window.canvases) if c.page.popup)
    assert not window.tabs.isTabVisible(index) and window.tabs.tabText(index) == "Motore {nome}  ⧉"
    window.set_edit_mode(True)
    assert window.tabs.isTabVisible(index)
    window.tabs.setCurrentIndex(index)
    window.set_edit_mode(False)                                # la scheda pop-up corrente si lascia
    assert not window.tabs.isTabVisible(index) and not window.current_canvas.page.popup
    assert window.show_page("motore_popup") and list(window.popups) == [("motore_popup", "")]


def test_popups_open_with_params_run_macros_and_close(window, bus, qapp):
    writes = bus._writer.writes
    publish(bus, "Motor_Running", True)
    window.macro_engine.run("apri_m1")
    window.macro_engine.run("apri_m2")
    assert len(window.popups) == 2
    p1 = window.popups[("motore_popup", params_key(MOTOR_1))]
    p2 = window.popups[("motore_popup", params_key(MOTOR_2))]
    assert p1.isVisible() and p1.windowTitle() == "Motore 1" and p2.windowTitle() == "Motore 2"
    flags = p1.windowFlags()   # sopra l'HMI (finestra Tool figlia), non sopra le altre applicazioni
    assert flags & Qt.WindowType.Tool == Qt.WindowType.Tool and not flags & Qt.WindowType.WindowStaysOnTopHint
    assert p1.parent() is window
    assert (p1.width(), p1.height()) == (300, 200)
    widgets = {w.spec.id: w for w in p1.canvas.widgets}
    assert widgets["pp_led"].spec.tag == "Motor_Running" and widgets["pp_led"].spec.label == "Marcia 1"
    assert widgets["pp_led"].value.value is True
    assert widgets["pp_text"].spec.props["text"] == "Motore 1: {value}"
    assert {"Motor_Start", "Motor_Running"} <= window.subscribed[0]
    # stessi parametri: nessuna nuova finestra; la pagina originale resta con i segnaposto
    window.macro_engine.run("apri_m1")
    assert len(window.popups) == 2 and window.project.page("motore_popup").widgets[0].tag == "{run}"

    # il pulsante della pop-up 2 comanda il motore 2
    start2 = next(w for w in p2.canvas.widgets if w.spec.id == "pp_start")
    start2.button.click()
    assert ("Reset_Alarm", True) in writes and ("Motor_Start", True) not in writes
    assert start2.running and not next(w for w in p1.canvas.widgets if w.spec.id == "pp_start").running
    process_until(lambda: not window.macro_engine.runs)

    # «chiudi pop-up» chiude solo la finestra da cui parte la macro
    next(w for w in p2.canvas.widgets if w.spec.id == "pp_close").button.click()
    process_until(lambda: len(window.popups) == 1)
    assert list(window.popups) == [("motore_popup", params_key(MOTOR_1))]
    # Esc chiude; il passaggio in modifica chiude tutte
    QTest.keyClick(p1, Qt.Key.Key_Escape)
    process_until(lambda: not window.popups)
    window.macro_engine.run("apri_m1")
    window.set_edit_mode(True)
    assert not window.popups


def test_new_popup_page_and_page_dialog(window, qapp):
    from hmi.editor import PageDialog

    window.set_edit_mode(True)
    canvas = window.new_page(ask=False, popup=True)
    assert canvas.page.popup and (canvas.page.width, canvas.page.height) == (400, 300) and canvas.page.title.startswith("Pop-up")
    dialog = PageDialog(window.project.page("motore_popup"), window.project.canvas, window._base_dir(), project=window.project)
    assert dialog.popup_check.isChecked() and "{nome}" in dialog.params_label.text() and "{start}" in dialog.params_label.text()
    dialog.popup_check.setChecked(False)
    assert dialog.apply() and not window.project.page("motore_popup").popup
