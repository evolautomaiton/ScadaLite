"""Telecamere: configurazione, istantanee e MJPEG via HTTP, flusso in thread, oggetto HMI e accesso remoto."""

from __future__ import annotations

import base64
import io
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from scada_core.cameras import (
    CameraError,
    CameraFeed,
    CameraHub,
    CameraSpec,
    cameras_path,
    check_cameras,
    fetch_one,
    fetch_snapshot,
    image_type,
    iter_mjpeg,
    load_cameras,
    save_cameras,
    sim_frame,
)
from scada_core.config import ConfigFile
from scada_core.errors import ConfigError

from .conftest import CONFIG_DIR

JPEG_A = b"\xff\xd8" + b"A" * 50 + b"\xff\xd9"
JPEG_B = b"\xff\xd8" + b"B" * 70 + b"\xff\xd9"


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condizione non raggiunta")
        time.sleep(0.02)


# ---- telecamera finta ------------------------------------------------------------------------------
class FakeCamera(BaseHTTPRequestHandler):
    frames = [JPEG_A]
    auth = "Basic " + base64.b64encode(b"admin:segreta").decode()
    hits = 0

    def log_message(self, *args):  # silenzio nei test
        pass

    def do_GET(self):  # noqa: N802
        type(self).hits += 1
        if self.path.startswith("/private") and self.headers.get("Authorization") != self.auth:
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="cam"')
            self.end_headers()
            return
        if self.path.endswith("/snap.jpg"):
            body = self.frames[self.hits % len(self.frames)]
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path.endswith("/video.mjpg"):
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            try:
                for i in range(200):
                    frame = (JPEG_A, JPEG_B)[i % 2]
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(frame) + frame + b"\r\n")
                    self.wfile.flush()
                    time.sleep(0.02)
            except (BrokenPipeError, ConnectionResetError):
                pass
        else:
            body = b"<html>pagina di login</html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


@pytest.fixture
def camera_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeCamera)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


# ---- configurazione -----------------------------------------------------------------------------------
def test_spec_validation_and_roundtrip(tmp_path):
    good = CameraSpec("ingresso", url="http://10.0.0.5/snap.jpg", password="${CAM_PW:-}", interval_s=0.5)
    assert good.problems() == []
    assert CameraSpec("x y", url="ftp://a").problems() == [
        "nome telecamera 'x y' non valido (lettere, cifre, _ . -)",
        "x y: indirizzo 'ftp://a' non valido (http://…, https://… oppure sim)",
    ]
    assert "intervallo" in CameraSpec("a", url="sim", interval_s=0).problems()[0]
    assert "modo" in CameraSpec("a", url="sim", mode="rtsp").problems()[0]
    assert check_cameras([good, good]) == ["telecamera duplicata 'ingresso'"]

    config = ConfigFile(data={}, base_dir=tmp_path)
    assert load_cameras(config) == []                       # nessun file: nessuna telecamera
    save_cameras(cameras_path(config), [good, CameraSpec("demo", url="sim", verify_tls=False)])
    raw = load_cameras(config, raw=True)
    assert raw[0].password == "${CAM_PW:-}" and raw == [good, CameraSpec("demo", url="sim", verify_tls=False)]
    assert load_cameras(config)[0].password == ""            # ${VAR} espansa
    with pytest.raises(ConfigError):
        save_cameras(cameras_path(config), [CameraSpec("", url="")])
    (tmp_path / "cameras.yaml").write_text("cameras:\n- name: a\n  url: sim\n  colore: rosso\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="chiavi sconosciute"):
        load_cameras(config)


def test_example_configuration():
    config = ConfigFile.load(CONFIG_DIR / "plant.yaml")
    assert [c.name for c in load_cameras(config)] == ["demo"]


# ---- lettura ------------------------------------------------------------------------------------------
def test_image_type_and_mjpeg_parser():
    assert image_type(JPEG_A) == "image/jpeg"
    assert image_type(b"\x89PNG\r\n\x1a\n....") == "image/png"
    assert image_type(sim_frame("x")) == "image/svg+xml"
    assert image_type(b"<html>") == ""
    stream = io.BytesIO(b"--b\r\nContent-Type: image/jpeg\r\n\r\n" + JPEG_A + b"\r\n--b\r\n\r\n" + JPEG_B + b"\r\n--b\r\n\r\n\xff\xd8incompleto")
    assert list(iter_mjpeg(stream, chunk=7)) == [JPEG_A, JPEG_B]


def test_fetch_snapshot_auth_and_errors(camera_server):
    assert fetch_snapshot(CameraSpec("c", url=camera_server + "/snap.jpg")) == (JPEG_A, "image/jpeg")
    with pytest.raises(CameraError, match="accesso negato"):
        fetch_snapshot(CameraSpec("c", url=camera_server + "/private/snap.jpg"))
    with pytest.raises(CameraError, match="accesso negato"):
        fetch_snapshot(CameraSpec("c", url=camera_server + "/private/snap.jpg", username="admin", password="sbagliata"))
    data, _ = fetch_snapshot(CameraSpec("c", url=camera_server + "/private/snap.jpg", username="admin", password="segreta"))
    assert data == JPEG_A
    with pytest.raises(CameraError, match="non è un'immagine"):
        fetch_snapshot(CameraSpec("c", url=camera_server + "/index.html"))
    with pytest.raises(CameraError, match="non raggiungibile"):
        fetch_snapshot(CameraSpec("c", url="http://127.0.0.1:1/snap.jpg", timeout_s=1))
    assert fetch_one(CameraSpec("c", url=camera_server + "/video.mjpg", mode="mjpeg")) == (JPEG_A, "image/jpeg")
    assert fetch_one(CameraSpec("c", url="sim"))[1] == "image/svg+xml"


def test_feed_snapshot_thread_starts_on_demand_and_stops_when_idle(camera_server):
    FakeCamera.frames = [JPEG_A, JPEG_B]
    try:
        feed = CameraFeed(CameraSpec("c", url=camera_server + "/snap.jpg", interval_s=0.1), idle_stop_s=0.5)
        assert feed.latest() is None and not feed.status().running
        feed.touch()
        wait_for(lambda: feed.latest() is not None and feed.latest().seq >= 3)
        assert {feed.latest().data} <= {JPEG_A, JPEG_B} and feed.error == ""
        wait_for(lambda: not feed.status().running, timeout=3)    # nessuno guarda più: si ferma
        hits = FakeCamera.hits
        time.sleep(0.3)
        assert FakeCamera.hits == hits
        feed.touch()                                               # riparte
        wait_for(lambda: feed.status().running)
        feed.stop()
        assert not feed.status().running
    finally:
        FakeCamera.frames = [JPEG_A]


def test_feed_mjpeg_and_errors(camera_server):
    feed = CameraFeed(CameraSpec("c", url=camera_server + "/video.mjpg", mode="mjpeg", interval_s=0.1))
    feed.touch()
    wait_for(lambda: feed.latest() is not None and feed.latest().seq >= 2)
    assert feed.latest().content_type == "image/jpeg"
    feed.stop()

    broken = CameraFeed(CameraSpec("c", url=camera_server + "/private/snap.jpg", interval_s=0.1))
    broken.touch()
    wait_for(lambda: broken.error != "")
    assert "accesso negato" in broken.error and broken.latest() is None
    broken.stop()


def test_hub_reload_keeps_unchanged_feeds():
    demo = CameraSpec("demo", url="sim")
    hub = CameraHub([demo, CameraSpec("b", url="sim")])
    feed = hub.get("demo")
    feed.touch()
    wait_for(lambda: feed.latest() is not None)
    other = hub.get("b")
    hub.reload([demo, CameraSpec("b", url="sim", interval_s=2)])
    assert hub.get("demo") is feed and hub.get("b") is not other
    hub.reload([demo])
    assert hub.names == ["demo"] and hub.get("b") is None
    hub.stop()


# ---- oggetto HMI ---------------------------------------------------------------------------------------
def test_camera_widget_shows_frames(qapp, registry):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from hmi.project import WidgetSpec
    from hmi.tag_bus import TagBus
    from hmi.widgets import create_widget
    from scada_core.cameras import set_hub

    from .test_hmi import Recorder, process_until

    hub = CameraHub([CameraSpec("demo", url="sim", interval_s=0.2)])
    set_hub(hub)
    try:
        spec = WidgetSpec(id="cam", type="camera", x=0, y=0, width=320, height=180, label="Ingresso", props={"camera": "demo"})
        widget = create_widget(spec, TagBus(Recorder()), registry)
        widget.show()
        process_until(lambda: not widget.view.image.isNull(), timeout=5)
        assert widget.config_problem() == "" and not widget.view.signal_lost
        widget.grab()        # disegno senza errori
        unknown = create_widget(WidgetSpec(id="c2", type="camera", x=0, y=0, width=100, height=80, props={"camera": "nessuna"}),
                                TagBus(Recorder()), registry)
        assert "non configurata" in unknown.config_problem() and unknown.view.feed is None
        assert "nessuna telecamera" in create_widget(WidgetSpec(id="c3", type="camera", x=0, y=0, width=100, height=80),
                                                     TagBus(Recorder()), registry).config_problem()
        widget.detach()
        QApplication.processEvents()
    finally:
        set_hub(None)
        hub.stop()


def test_camera_editor_saves_file(qapp, tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    from hmi.camera_editor import CameraEditorDialog

    from .test_hmi import process_until

    path = tmp_path / "cameras.yaml"
    dialog = CameraEditorDialog(path, [])
    dialog.add()
    dialog.url_edit.setText("sim")
    dialog.url_edit.textEdited.emit("sim")
    dialog.name_edit.setText("cancello")
    dialog.name_edit.textEdited.emit("cancello")
    dialog.probe()
    process_until(lambda: dialog._probe is None, timeout=5)
    assert dialog.probe_label.text().startswith("✓")
    dialog.save()
    assert dialog.saved is not None
    assert [c.name for c in load_cameras(ConfigFile(data={}, base_dir=tmp_path))] == ["cancello"]
