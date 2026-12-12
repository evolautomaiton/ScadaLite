"""Accesso remoto, parte Qt: progetto per il browser e comandi verificati sul server."""

from __future__ import annotations

import json
import os
import time

import pytest

from scada_core.models import Quality, TagValue
from web_remote.security import AuditLog, RemoteUser, SessionStore

from .conftest import CONFIG_DIR

pytest.importorskip("PySide6")

from hmi.params import params_key  # noqa: E402
from hmi.tag_bus import TagBus  # noqa: E402
from web_remote.backend import MOMENTARY_MAX_S, Backend, CommandError, project_files, project_payload  # noqa: E402

from .test_hmi import Recorder, process_until  # noqa: E402
from .test_popup import MOTOR_1, popup_project  # noqa: E402


def session(role="operatore"):
    user = RemoteUser("mario" if role == "operatore" else "vera", role, "x", "y")
    return SessionStore().create(user, "10.0.0.7")[1]


@pytest.fixture
def remote(qapp, registry, tmp_path):
    project = popup_project()
    project.page("motore").widgets.append(project.page("motore").widgets[0].__class__.from_dict(
        {"id": "btn_hold", "type": "button", "tag": "Reset_Alarm", "x": 0, "y": 0, "props": {"mode": "momentary"},
         "disable_tag": "Alarm_Active", "disable_when": True}, "t"))
    path = project.save(tmp_path / "progetto.json")
    bus = TagBus(Recorder())
    sent = []
    backend = Backend(bus, registry, path, AuditLog(tmp_path / "audit.log"), broadcast=sent.append)
    backend.sent = sent
    backend.audit_path = tmp_path / "audit.log"
    yield backend
    for client in list(backend.clients):
        backend.detach(client)


def publish(bus, name, value, quality=Quality.GOOD):
    bus.publish(TagValue(name, value, quality))
    process_until(lambda: bus.last_value(name) is not None and bus.last_value(name).value == value)


def test_payload_hides_macro_steps_and_server_paths(registry):
    project = popup_project()
    payload = project_payload(project, registry)
    assert [p["id"] for p in payload["pages"]] == ["motore", "serbatoio", "trend", "motore_popup"]
    assert payload["pages"][3]["popup"] and payload["pages"][0]["width"] > 0
    assert payload["macros"]["marcia"] == {"name": "Marcia", "confirm": ""} and "steps" not in json.dumps(payload["macros"])
    assert payload["tags"]["Motor_Start"]["writable"] and payload["tags"]["Recipe_Number"]["integer"]
    assert len(payload["tag_list"]) == len(list(registry))                  # storico: tutti i tag, anche fuori dalle pagine
    assert next(r for r in payload["tag_list"] if r[0] == "Tank_Level")[1] == registry.get("Tank_Level").description
    ms = next(w for w in payload["pages"][1]["widgets"] if w["type"] == "multistate")
    assert all("background" in s for s in ms["props"]["states"])          # stati normalizzati
    assert str(CONFIG_DIR) not in json.dumps(payload)
    assert project_files(project) == {"images/serbatoio.svg"}


def test_viewer_can_navigate_but_not_command(remote):
    sent = []
    client = remote.attach(session("visualizzatore"), sent.append)
    assert client.handle({"action": "navigate", "page": "motore", "widget": "nav_motore_trend"}) == {"ok": True}
    assert sent[-1] == {"type": "navigate", "page": "trend"}
    for msg in ({"action": "click", "page": "motore", "widget": "btn_start"},
                {"action": "macro", "page": "motore", "widget": "macro_avvio"},
                {"action": "set", "page": "motore", "widget": "in_setpoint", "value": 10}):
        with pytest.raises(CommandError, match="solo visualizzare"):
            client.handle(msg)
    assert remote.bus._writer.writes == []


def test_operator_commands_are_resolved_and_checked_on_the_server(remote):
    bus, writes = remote.bus, remote.bus._writer.writes
    client = remote.attach(session(), lambda _m: None)
    publish(bus, "Motor_Start", False)
    client.handle({"action": "click", "page": "motore", "widget": "btn_start"})          # toggle
    assert writes[-1] == ("Motor_Start", True)
    client.handle({"action": "set", "page": "motore", "widget": "in_setpoint", "value": "1500,5"})
    assert writes[-1] == ("Speed_Setpoint", 1500.5)
    with pytest.raises(CommandError, match="fuori range"):
        client.handle({"action": "set", "page": "motore", "widget": "in_setpoint", "value": 5000})
    with pytest.raises(CommandError, match="non è un numero"):
        client.handle({"action": "set", "page": "motore", "widget": "in_setpoint", "value": "abc"})
    for msg, error in (({"action": "click", "page": "motore", "widget": "fantasma"}, "oggetto inesistente"),
                       ({"action": "click", "page": "nessuna", "widget": "btn_start"}, "pagina inesistente"),
                       ({"action": "set", "page": "motore", "widget": "btn_start", "value": 1}, "azione non valida"),
                       ({"action": "click", "page": "motore", "widget": "led_running"}, "non comanda un tag"),
                       ({"action": "click", "page": "motore_popup", "widget": "pp_start"}, "pop-up si apre solo")):
        with pytest.raises(CommandError, match=error):
            client.handle(msg)
    # impulso temporizzato dal server
    client.handle({"action": "click", "page": "motore", "widget": "btn_reset"})
    assert writes[-1] == ("Reset_Alarm", True)
    process_until(lambda: writes[-1] == ("Reset_Alarm", False), timeout=3)
    audit = [json.loads(line) for line in remote.audit_path.read_text().splitlines()]
    assert {"event": "write", "user": "mario", "ip": "10.0.0.7", "tag": "Speed_Setpoint"}.items() <= audit[1].items()


def test_momentary_button_is_released_on_disconnect_and_disabled_by_tag(remote, monkeypatch):
    bus, writes = remote.bus, remote.bus._writer.writes
    client = remote.attach(session(), lambda _m: None)
    with pytest.raises(CommandError, match="disattivato"):             # tag di disattivazione senza valore
        client.handle({"action": "press", "page": "motore", "widget": "btn_hold"})
    publish(bus, "Alarm_Active", True)
    with pytest.raises(CommandError, match="disattivato"):
        client.handle({"action": "press", "page": "motore", "widget": "btn_hold"})
    publish(bus, "Alarm_Active", False)
    client.handle({"action": "press", "page": "motore", "widget": "btn_hold"})
    assert writes[-1] == ("Reset_Alarm", True) and "Reset_Alarm" in client.held
    client.handle({"action": "release", "page": "motore", "widget": "btn_hold"})
    assert writes[-1] == ("Reset_Alarm", False) and not client.held
    client.handle({"action": "press", "page": "motore", "widget": "btn_hold"})
    remote.detach(client)                                               # browser chiuso con il tasto premuto
    assert writes[-1] == ("Reset_Alarm", False)
    assert MOMENTARY_MAX_S <= 10


def test_popups_are_opened_by_the_server_with_their_params(remote):
    sent, writes = [], remote.bus._writer.writes
    client = remote.attach(session(), sent.append)
    remote.project.page("motore").widgets.append(remote.project.page("motore").widgets[0].__class__.from_dict(
        {"id": "apri1", "type": "macro_button", "x": 0, "y": 0, "props": {"macro": "apri_m1"}}, "t"))
    client.handle({"action": "macro", "page": "motore", "widget": "apri1"})
    opened = next(m for m in sent if m["type"] == "popup_open")
    assert opened["page"] == "motore_popup" and opened["params"] == MOTOR_1 and opened["title"] == "Motore 1"
    popup = opened["id"]
    client.handle({"action": "macro", "popup": popup, "widget": "pp_start"})
    assert ("Motor_Start", True) in writes
    assert any(m["type"] == "runs" and f"marcia|{params_key(MOTOR_1)}" in m["keys"] for m in sent)
    with pytest.raises(CommandError, match="non più aperta"):
        client.handle({"action": "macro", "popup": "inventata", "widget": "pp_start"})
    client.handle({"action": "macro", "popup": popup, "widget": "pp_close"})   # passo «chiudi pop-up»
    assert {"type": "popup_close", "id": popup} in sent and popup not in client.popups


def test_values_alarms_history_and_project_reload(remote, tmp_path):
    bus = remote.bus
    client = remote.attach(session("visualizzatore"), lambda _m: None)
    publish(bus, "Tank_Level", 91.0)
    remote.flush()
    values = next(m for m in remote.sent if m["type"] == "values")["values"]
    assert values["Tank_Level"][0] == 91.0 and values["Tank_Level"][1] is True
    assert any(m["type"] == "alarms" and any(a["tag"] == "Tank_Level" and a["active"] for a in m["alarms"]) for m in remote.sent)
    init = remote.init_message(client)
    assert init["role"] == "visualizzatore" and init["values"]["Tank_Level"][0] == 91.0
    assert remote.history(["Tank_Level", "Ghost"], 600)["Tank_Level"][-1][1] == 91.0
    assert "Ghost" not in remote.history(["Ghost"], 600)
    received = []
    client.send = received.append
    project = remote.project
    project.pages[0].title = "Motore rinominato"
    project.save(remote.project_path)
    os.utime(remote.project_path, (time.time() + 5, time.time() + 5))
    assert remote.check_project() and received[-1]["type"] == "init"
    assert received[-1]["project"]["pages"][0]["title"] == "Motore rinominato"


def test_recipe_button_saves_lists_reads_and_loads_from_remote(remote):
    bus, writes = remote.bus, remote.bus._writer.writes
    assert remote.payload["recipes"]["formato"] == {"name": "Formato", "tags": ["Speed_Setpoint", "Recipe_Number"]}
    viewer = remote.attach(session("visualizzatore"), lambda _m: None)
    with pytest.raises(CommandError, match="solo visualizzare"):
        viewer.handle({"action": "recipe_list", "page": "serbatoio", "widget": "btn_ricetta_salva"})
    client = remote.attach(session(), lambda _m: None)
    save = {"page": "serbatoio", "widget": "btn_ricetta_salva"}
    load = {"page": "serbatoio", "widget": "btn_ricetta_carica"}
    assert client.handle({"action": "recipe_list", **save}) == {"ok": True, "saved": []}
    with pytest.raises(CommandError, match="nessun tag ha un valore"):
        client.handle({"action": "recipe_save", "name": "Vuota", **save})
    publish(bus, "Speed_Setpoint", 1200.0)
    publish(bus, "Recipe_Number", 4)
    result = client.handle({"action": "recipe_save", "name": "Vasetto 250 g", **save})
    assert result["ok"] and "2 valori" in result["text"]
    assert (remote.recipe_store.folder("formato") / "Vasetto 250 g.json").exists()
    with pytest.raises(CommandError, match="esiste già"):           # sovrascrive solo se confermato
        client.handle({"action": "recipe_save", "name": "Vasetto 250 g", **save})
    client.handle({"action": "recipe_save", "name": "Vasetto 250 g", "overwrite": True, **save})
    with pytest.raises(CommandError, match="azione non valida"):     # il pulsante «salva» non carica
        client.handle({"action": "recipe_load", "name": "Vasetto 250 g", **save})
    listed = client.handle({"action": "recipe_list", **load})["saved"]
    assert [d["name"] for d in listed] == ["Vasetto 250 g"]
    read = client.handle({"action": "recipe_read", "name": "Vasetto 250 g", **load})
    assert read["values"] == {"Speed_Setpoint": 1200.0, "Recipe_Number": 4}
    with pytest.raises(CommandError, match="non trovata"):
        client.handle({"action": "recipe_read", "name": "Altra", **load})
    writes.clear()
    result = client.handle({"action": "recipe_load", "name": "Vasetto 250 g", **load})
    assert "2 valori scritti" in result["text"]
    assert sorted(writes) == [("Recipe_Number", 4), ("Speed_Setpoint", 1200.0)]
    events = [json.loads(line)["event"] for line in remote.audit_path.read_text().splitlines()]
    assert "recipe_save" in events and "recipe_load" in events


def test_remote_macro_recipe_step_needs_a_fixed_name(remote):
    client = remote.attach(session(), lambda _m: None)
    assert "nome fisso" in client._macro_recipe("load", "formato", "")
    assert "non trovata" in client._macro_recipe("load", "formato", "Inesistente")
