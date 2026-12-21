"""Accesso remoto, servizio HTTPS: login con TOTP, cookie e CSRF, reti ammesse, WebSocket.

Il server gira nel suo thread come in esercizio; il client aiohttp in un altro thread, mentre il
thread principale fa girare gli eventi Qt (dove vivono backend e comandi)."""

from __future__ import annotations

import asyncio
import json
import socket
import ssl
import threading
import time

import pytest

pytest.importorskip("aiohttp")
pytest.importorskip("PySide6")

import aiohttp  # noqa: E402

from scada_core.config import ConfigFile  # noqa: E402
from web_remote.backend import Backend  # noqa: E402
from web_remote.config import RemoteConfig  # noqa: E402
from web_remote.security import AuditLog, UserStore, totp_code  # noqa: E402
from web_remote.server import COOKIE, QtInvoker, RemoteServer  # noqa: E402
from web_remote.tls import generate_self_signed, server_context  # noqa: E402

from .test_hmi import Recorder, process_until  # noqa: E402
from .test_popup import popup_project  # noqa: E402

PASSWORD = "una-password-lunga-42"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def service(qapp, registry, tmp_path, monkeypatch):
    import web_remote.server as srv
    from hmi.tag_bus import TagBus

    monkeypatch.setattr(srv, "FAIL_DELAY_S", 0.05)   # in esercizio 1 s

    config = {"remote": {"enabled": True, "host": "127.0.0.1", "port": free_port(), "allow": ["127.0.0.0/8"],
                                    "lockout": {"attempts": 3, "minutes": 5}}}
    config = ConfigFile(data=config, base_dir=tmp_path)
    remote = RemoteConfig.from_config(config)
    users = UserStore(remote.users_file)
    operator = users.add("mario", PASSWORD, "operatore")
    viewer = users.add("vera", PASSWORD, "visualizzatore")
    cert, key = tmp_path / "c.pem", tmp_path / "k.pem"
    generate_self_signed(cert, key, ["127.0.0.1"])
    audit = AuditLog(tmp_path / "audit.log")
    bus = TagBus(Recorder())
    from hmi.history import MemoryHistory

    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "daemon.log").write_text("2026-12-12 10:00:00 | INFO     | avvio\n"
                                      "2026-12-12 10:00:01 | ERROR    | MariaDB non raggiunto\n", encoding="utf-8")
    (tmp_path / "segreto.log").write_text("fuori dalla cartella dei log\n", encoding="utf-8")
    now = time.time()
    history = MemoryHistory({"Speed_Setpoint": [(now - 7200, 1000.0), (now - 60, 1500.5)], "Tank_Level": [(now - 30, 42.0)]})
    server = RemoteServer(remote, users, audit, server_context(cert, key), QtInvoker(), history, logs)
    backend = Backend(bus, registry, popup_project().save(tmp_path / "p.json"), audit, broadcast=server.broadcast)
    server.start(backend)
    yield {"server": server, "base": f"https://127.0.0.1:{remote.port}", "users": users, "bus": bus,
           "secrets": {"mario": operator.totp_secret, "vera": viewer.totp_secret}, "audit": tmp_path / "audit.log"}
    server.stop()


def run_client(coro_factory):
    """Esegue il client in un altro thread facendo girare intanto gli eventi Qt."""
    box = {}

    def target():
        try:
            box["result"] = asyncio.run(coro_factory())
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc

    thread = threading.Thread(target=target)
    thread.start()
    process_until(lambda: not thread.is_alive(), timeout=30)
    if "error" in box:
        raise box["error"]
    return box["result"]


def client_session():
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=context), cookie_jar=aiohttp.CookieJar(unsafe=True))


async def login(http, base, user, secret, code=None, password=PASSWORD):
    response = await http.post(f"{base}/api/login", json={"user": user, "password": password,
                                                          "code": code or totp_code(secret, int(time.time() // 30))},
                               headers={"Origin": base})
    return response.status, await response.json(), response


def test_security_headers_and_login_flow(service):
    base, secrets = service["base"], service["secrets"]

    async def scenario():
        async with client_session() as http:
            index = await http.get(f"{base}/")
            headers = index.headers
            assert "frame-ancestors 'none'" in headers["Content-Security-Policy"] and "unsafe-inline" not in headers["Content-Security-Policy"]
            assert headers["Strict-Transport-Security"] and headers["X-Content-Type-Options"] == "nosniff"
            assert (await http.get(f"{base}/api/session")).status == 401
            # password giusta ma codice sbagliato, utente inesistente: stessa risposta generica
            status, body, _ = await login(http, base, "mario", secrets["mario"], code="000000")
            assert status == 401 and body["error"] == "Credenziali non valide"
            status, body, _ = await login(http, base, "nessuno", secrets["mario"])
            assert status == 401 and body["error"] == "Credenziali non valide"
            # login senza Origin (altro sito / script): rifiutato
            no_origin = await http.post(f"{base}/api/login", json={"user": "mario"})
            assert no_origin.status == 403
            status, body, response = await login(http, base, "mario", secrets["mario"])
            assert status == 200 and body["role"] == "operatore"
            cookie = response.headers["Set-Cookie"]
            assert cookie.startswith(COOKIE) and "HttpOnly" in cookie and "Secure" in cookie and "SameSite=Strict" in cookie
            csrf = body["csrf"]
            # stesso codice TOTP riusato: rifiutato (anti-replay)
            async with client_session() as other:
                assert (await login(other, base, "mario", secrets["mario"]))[0] == 401
            # file: solo quelli del progetto, mai fuori dalla cartella
            assert (await http.get(f"{base}/api/file", params={"f": "../plant.yaml"})).status == 404
            # logout senza token CSRF: rifiutato; con il token: esce
            assert (await http.post(f"{base}/api/logout", json={}, headers={"Origin": base})).status == 403
            assert (await http.post(f"{base}/api/logout", json={}, headers={"Origin": base, "X-CSRF-Token": csrf})).status == 200
            assert (await http.get(f"{base}/api/session")).status == 401
        return True

    assert run_client(scenario)
    events = [json.loads(line)["event"] for line in service["audit"].read_text().splitlines()]
    assert events.count("login_failed") >= 3 and "login" in events and "logout" in events


def test_lockout_after_repeated_failures(service):
    base, secrets = service["base"], service["secrets"]

    async def scenario():
        async with client_session() as http:
            for _ in range(3):
                await login(http, base, "vera", secrets["vera"], password="sbagliata-sbagliata")
            status, body, _ = await login(http, base, "vera", secrets["vera"])
            return status, body

    status, body = run_client(scenario)
    assert status == 429 and "Troppi tentativi" in body["error"]


def test_websocket_requires_csrf_and_enforces_roles(service):
    base, secrets = service["base"], service["secrets"]
    writes = service["bus"]._writer.writes

    async def scenario():
        out = {}
        async with client_session() as http:
            _, body, _ = await login(http, base, "vera", secrets["vera"])
            ws = await http.ws_connect(f"{base.replace('https', 'wss')}/ws", origin=base)
            await ws.send_json({"type": "hello", "csrf": "sbagliato"})
            msg = await ws.receive()
            out["bad_csrf"] = msg.type
            ws = await http.ws_connect(f"{base.replace('https', 'wss')}/ws", origin=base)
            await ws.send_json({"type": "hello", "csrf": body["csrf"]})
            init = await ws.receive_json(timeout=5)
            out["init"] = (init["type"], init["role"], len(init["project"]["pages"]))
            await ws.send_json({"type": "command", "id": 1, "action": "click", "page": "motore", "widget": "btn_start"})
            while True:
                reply = await ws.receive_json(timeout=5)
                if reply["type"] == "result":
                    out["viewer_cmd"] = reply
                    break
            await ws.close()
        async with client_session() as http:
            status, body, _ = await login(http, base, "mario", secrets["mario"],
                                          code=totp_code(secrets["mario"], int(time.time() // 30)))
            ws = await http.ws_connect(f"{base.replace('https', 'wss')}/ws", origin=base)
            await ws.send_json({"type": "hello", "csrf": body["csrf"]})
            init = await ws.receive_json(timeout=5)
            out["init_clock"] = (init["type"], init.get("now"), time.time())
            await ws.send_json({"type": "command", "id": 2, "action": "set", "page": "motore", "widget": "in_setpoint", "value": 1200})
            while True:
                reply = await ws.receive_json(timeout=5)
                if reply["type"] == "result":
                    out["operator_cmd"] = reply
                    break
            await ws.close()
        return out

    out = run_client(scenario)
    kind, server_now, local_now = out["init_clock"]
    assert kind == "init" and abs(server_now - local_now) < 5   # ora del server per i trend del browser
    assert out["bad_csrf"] in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)
    assert out["init"] == ("init", "visualizzatore", 4)
    assert not out["viewer_cmd"]["ok"] and "solo visualizzare" in out["viewer_cmd"]["error"]
    assert out["operator_cmd"]["ok"] and ("Speed_Setpoint", 1200.0) in writes


def test_disabling_a_user_closes_open_sessions(service, monkeypatch):
    import web_remote.server as srv

    monkeypatch.setattr(srv, "SESSION_CHECK_S", 0.2)
    base, secrets, users = service["base"], service["secrets"], service["users"]

    async def scenario():
        async with client_session() as http:
            _, body, _ = await login(http, base, "vera", secrets["vera"])
            ws = await http.ws_connect(f"{base.replace('https', 'wss')}/ws", origin=base)
            await ws.send_json({"type": "hello", "csrf": body["csrf"]})
            await ws.receive_json(timeout=5)
            users.set_enabled("vera", False)
            while True:
                msg = await ws.receive(timeout=10)
                if msg.type == aiohttp.WSMsgType.TEXT and json.loads(msg.data)["type"] == "logout":
                    return json.loads(msg.data)["reason"]
                if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED):
                    return "chiuso"

    assert run_client(scenario) in ("utente disattivato", "chiuso")


def test_log_and_history_views(service):
    base, secrets = service["base"], service["secrets"]

    async def scenario():
        async with client_session() as http:
            assert (await http.get(f"{base}/api/logs")).status == 401
            assert (await login(http, base, "vera", secrets["vera"]))[0] == 200
            assert (await http.get(f"{base}/api/logs")).status == 403              # log: solo operatori
            assert (await http.get(f"{base}/api/log", params={"f": "daemon.log"})).status == 403
            records = await (await http.get(f"{base}/api/records", params={"tag": "Speed_Setpoint", "hours": "1"})).json()
            assert [r[1:3] for r in records["records"]] == [["Speed_Setpoint", 1500.5]]      # storico: tutti i ruoli
            everything = await (await http.get(f"{base}/api/records", params={"hours": "24"})).json()
            assert len(everything["records"]) == 3 and everything["records"][0][1] == "Tank_Level"   # dal più recente
            assert (await (await http.get(f"{base}/api/records", params={"tag": "Nessuno"})).json())["error"]
            assert (await http.get(f"{base}/api/records", params={"hours": "abc"})).status == 400
            bad = await (await http.get(f"{base}/api/records", params={"start": "200", "end": "100"})).json()
            assert "fine" in bad["error"]
        async with client_session() as http:
            assert (await login(http, base, "mario", secrets["mario"]))[0] == 200
            files = (await (await http.get(f"{base}/api/logs")).json())["files"]
            assert [f["name"] for f in files] == ["daemon.log"] and "/" not in json.dumps(files)
            log = await (await http.get(f"{base}/api/log", params={"f": "daemon.log", "level": "ERROR"})).json()
            assert log["lines"] == ["2026-12-12 10:00:01 | ERROR    | MariaDB non raggiunto"]
            for name in ("../segreto.log", "segreto.log", "/etc/passwd"):                  # solo i file elencati
                assert (await http.get(f"{base}/api/log", params={"f": name})).status == 404
        return True

    assert run_client(scenario)
    events = [json.loads(line) for line in service["audit"].read_text().splitlines()]
    assert any(e["event"] == "log_view" and e["file"] == "daemon.log" for e in events)
    assert any(e["event"] == "history_query" and e["user"] == "vera" for e in events)


# ---- accesso remoto -----------------------------------------------------------------------------------
def test_remote_camera_endpoint(service):
    from scada_core.cameras import CameraHub, CameraSpec

    server, base = service["server"], service["base"]
    hub = CameraHub([CameraSpec("demo", url="sim", interval_s=0.2), CameraSpec("privata", url="sim")])
    server.cameras = hub
    server.backend.cameras = ({"demo"}, False)          # solo le telecamere usate dal progetto

    async def scenario():
        async with client_session() as http:
            assert (await http.get(f"{base}/api/camera?name=demo")).status == 401
            await login(http, base, "vera", service["secrets"]["vera"])
            response = await http.get(f"{base}/api/camera?name=demo")
            body = await response.read()
            assert response.status == 200 and body.startswith(b"<svg")
            assert response.headers["Content-Type"] == "image/svg+xml" and "sandbox" in response.headers["Content-Security-Policy"]
            assert response.headers["X-Camera-Interval"] == "0.5" and response.headers["X-Camera-Stale"] == "0"
            assert response.headers["Cache-Control"] == "no-store"
            assert (await http.get(f"{base}/api/camera?name=privata")).status == 404
            assert (await http.get(f"{base}/api/camera?name=boh")).status == 404

    try:
        run_client(scenario)
    finally:
        hub.stop()

