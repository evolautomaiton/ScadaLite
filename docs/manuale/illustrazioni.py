"""Illustrazioni del manuale: gli oggetti HMI disegnati dalle loro classi vere, con valori d'esempio.

Si esegue offscreen (QT_QPA_PLATFORM=offscreen) da `genera_manuale.py`; le immagini PNG vanno nella
cartella indicata. Il progetto d'esempio è la copia fissa di `tests/fixtures`, così le immagini
non dipendono dal progetto dell'impianto in `config/`.
"""

from __future__ import annotations

import math
import time
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtGui import QColor, QPainter, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
BACKGROUND = "#1e2329"
SCALE = 2          # immagini a doppia risoluzione: nitide anche stampate


def _app() -> QApplication:
    app = QApplication.instance() or QApplication([])
    app.setApplicationName("scada-lite HMI")
    return app


def _registry(extra: list[Any] = ()):  # tabella tag d'esempio + tag aggiuntivi
    from scada_core.registry import TagRegistry, read_tag_file

    return TagRegistry([*read_tag_file(FIXTURES / "tags.csv"), *extra])


def _values() -> dict[str, Any]:
    return {
        "Motor_Start": True, "Motor_Running": True, "Alarm_Active": False, "Reset_Alarm": False,
        "Speed_Setpoint": 1500, "Speed_Actual": 1462.0, "Tank_Level": 67.4, "Temperature": 48.6,
        "Batch_Count": 1287, "Recipe_Number": 2, "Batch_Code": "L2026-1214-A",
    }


def _grab(widget: QWidget, path: Path) -> None:
    widget.show()
    for _ in range(3):
        QApplication.processEvents()
    size = widget.size()
    pixmap = QPixmap(size.width() * SCALE, size.height() * SCALE)
    pixmap.setDevicePixelRatio(SCALE)
    pixmap.fill(QColor(BACKGROUND))
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    widget.render(painter, QPoint(0, 0))
    painter.end()
    pixmap.save(str(path))
    widget.close()


class _Scene:
    """Una pagina con alcuni oggetti, per una illustrazione."""

    def __init__(self, width: int, height: int, extra_tags: list[Any] = ()) -> None:
        from hmi.tag_bus import TagBus

        self.registry = _registry(list(extra_tags))
        self.bus = TagBus(lambda name, value: None)
        self.page = QWidget()
        self.page.resize(width, height)
        self.page.setAutoFillBackground(True)
        self.page.setStyleSheet(f"background:{BACKGROUND}")
        self.widgets: list[Any] = []

    def add(self, kind: str, x: int, y: int, w: int, h: int, tag: str | None = None, label: str = "", **props: Any) -> Any:
        from hmi.project import WidgetSpec
        from hmi.widgets import create_widget

        spec = WidgetSpec(f"{kind}_{len(self.widgets)}", kind, x, y, w, h, tag, label, props=props)
        widget = create_widget(spec, self.bus, self.registry, self.page)
        self.widgets.append(widget)
        return widget

    def publish(self, values: dict[str, Any], when: datetime | None = None) -> None:
        from scada_core.models import Quality, TagValue

        for name, value in values.items():
            self.bus.publish(TagValue(name, value, Quality.GOOD, when or datetime.now(timezone.utc)))
        QApplication.processEvents()

    def save(self, path: Path) -> None:
        _grab(self.page, path)


def _ais_snapshot() -> str:
    from plc_daemon.ais import parse_ais_address
    from plc_daemon.marine_sim import INTERCEPT_PERIOD_S, MarineWorld
    from plc_daemon.nmea0183 import Nmea0183TagSource
    from scada_core.registry import TagRegistry

    source = Nmea0183TagSource(TagRegistry(), None)
    world = MarineWorld()
    meet = (math.floor(1_797_000_000 / INTERCEPT_PERIOD_S) + 0.5) * INTERCEPT_PERIOD_S
    for t in range(int(meet - 300) - 35, int(meet - 300) + 1):
        for line in world.nmea0183(t):
            source.feed(line)
    return source.ais.value(parse_ais_address("AIS.targets"))


# ---- illustrazioni ------------------------------------------------------------------------------
def oggetti(out: Path) -> list[str]:
    """Un'immagine per oggetto (o gruppo di oggetti simili). Restituisce i nomi dei file."""
    from scada_core.models import DataType, TagDefinition

    made: list[str] = []
    values = _values()

    def done(scene: _Scene, name: str, extra: dict[str, Any] | None = None) -> None:
        scene.publish({**values, **(extra or {})})
        scene.save(out / name)
        made.append(name)

    s = _Scene(560, 80)
    s.add("button", 20, 15, 160, 50, "Motor_Start", "Marcia / Arresto", mode="toggle", on_color="#27ae60")
    s.add("button", 200, 15, 160, 50, "Reset_Alarm", "Reset allarmi", mode="pulse")
    s.add("button", 380, 15, 160, 50, "Speed_Setpoint", "Velocità 1500", mode="set", value=1500)
    done(s, "pulsante.png")

    s = _Scene(460, 60)
    s.add("led", 20, 10, 200, 40, "Motor_Running", "Motore in marcia")
    s.add("led", 240, 10, 200, 40, "Alarm_Active", "Allarme", on_color="#e74c3c", off_color="#3b4450")
    done(s, "led.png")

    s = _Scene(480, 80)
    s.add("numeric_display", 20, 12, 210, 56, "Speed_Actual", "Velocità attuale", decimals=0)
    s.add("numeric_display", 250, 12, 210, 56, "Temperature", "Temperatura olio", decimals=1, color="#f5b041")
    done(s, "visualizzatore.png")

    s = _Scene(520, 80)
    s.add("numeric_input", 20, 12, 220, 56, "Speed_Setpoint", "Setpoint velocità", min=0, max=3000, decimals=0)
    s.add("numeric_input", 270, 12, 230, 56, "Speed_Setpoint", "Con pulsanti ▲▼", min=0, max=3000, decimals=0,
          updown=True, step=50)
    done(s, "inserimento.png")

    from hmi.keypad import NumericKeypad  # tastierino a schermo
    pad = NumericKeypad("Setpoint velocità", "1500", decimals=False, negative=False, hint="da 0 a 3000 rpm")
    pad.resize(pad.sizeHint())
    _grab(pad, out / "tastierino.png")
    made.append("tastierino.png")

    operator = TagDefinition("Operator_Code", "ns=3;s=Op", DataType.STRING, writable=True, description="Codice operatore")
    s = _Scene(580, 80, [operator])
    s.add("text_input", 20, 12, 300, 56, "Batch_Code", "Codice lotto", max_length=20)
    s.add("text_input", 350, 12, 210, 56, "Operator_Code", "Codice operatore", password=True)
    done(s, "inserimento_testo.png", {"Operator_Code": "4711"})

    from hmi.keypad import TextKeyboard  # tastiera a schermo
    keyboard = TextKeyboard("Codice lotto", "L2026-1214-A", max_length=20)
    keyboard.resize(keyboard.sizeHint())
    _grab(keyboard, out / "tastiera.png")
    made.append("tastiera.png")

    s = _Scene(640, 220)
    s.add("slider", 20, 20, 320, 70, "Speed_Setpoint", "Slider orizzontale", min=0, max=3000, step=50)
    s.add("slider", 360, 10, 90, 200, "Tank_Level", "Verticale", min=0, max=100, step=1, orientation="vertical",
          color="#1abc9c", ticks=5)
    s.add("knob", 460, 15, 170, 190, "Speed_Setpoint", "Manopola", min=0, max=3000, step=50, color="#f39c12")
    done(s, "slider_manopola.png")

    s = _Scene(560, 170)
    s.add("bar_gauge", 20, 20, 420, 50, "Speed_Actual", "Velocità", min=0, max=3000, decimals=0)
    s.add("bar_gauge", 20, 95, 420, 50, "Temperature", "Temperatura", min=0, max=100, color="#f5b041")
    s.add("bar_gauge", 460, 15, 80, 140, "Tank_Level", "Livello", min=0, max=100, orientation="vertical", color="#1abc9c")
    done(s, "barra.png")

    s = _Scene(720, 230)
    pointers = [{"tag": "Speed_Setpoint", "label": "Setpoint", "color": "#f5b041", "shape": "triangle"},
                {"value": 2500, "label": "Limite", "color": "#e74c3c", "shape": "line"}]
    s.add("gauge", 10, 10, 230, 210, "Speed_Actual", "Lancetta e arco", min=0, max=3000, major_step=500, minor_step=100,
          sweep=240, style="needle_arc", decimals=0, zones="2400-2700 #f1c40f; 2700-3000 #e74c3c", pointers=pointers)
    s.add("gauge", 250, 10, 220, 210, "Temperature", "Arco di riempimento", min=0, max=100, style="arc", sweep=270,
          arc_color="#f5b041", zones="80-100 #e74c3c")
    s.add("gauge", 480, 10, 230, 210, "Tank_Level", "Semicerchio", min=0, max=100, style="needle", sweep=180, major_step=25)
    done(s, "gauge.png")

    s = _Scene(560, 120)
    s.add("text", 20, 15, 250, 36, None, text="Serbatoio olio S1", font_size=18, bold=True)
    s.add("text", 20, 60, 250, 46, None, text="Testo su più righe,\ncorsivo e centrato", italic=True, align="center",
          color="#8a949e", font_size=13)
    s.add("text", 300, 20, 240, 40, "Tank_Level", text="Livello {value} {unit}", font_size=16, bold=True,
          color="#1abc9c", background="#141a1f", border_color="#39424c", align="center")
    done(s, "testo.png")

    s = _Scene(560, 110)
    s.add("clock", 20, 15, 250, 36, None, text="{date} {time}", font_size=18, bold=True)
    s.add("clock", 20, 60, 250, 36, None, text="{weekday} {day} {month_name} {year}", color="#8a949e", font_size=14)
    s.add("clock", 300, 15, 240, 80, None, text="{hm}", font_size=40, bold=True, color="#1abc9c", align="center",
          background="#141a1f", border_color="#39424c")
    done(s, "data_ora.png")

    s = _Scene(300, 330)
    s.add("image", 20, 10, 260, 310, None, file=str(FIXTURES / "images" / "serbatoio.svg"))
    s.add("text", 140, 130, 120, 30, "Tank_Level", text="{value} {unit}", font_size=16, bold=True, color="#1abc9c",
          background="#141a1f", border_color="#39424c", align="center")
    done(s, "immagine.png")

    states = [{"value": 0, "text": "Fermo", "background": "#5a6470"},
              {"value": 1, "text": "In marcia", "background": "#27ae60"},
              {"value": 2, "text": "Allarme", "background": "#c0392b", "blink": True},
              {"text": "Stato {value}?", "background": "#2b3036", "color": "#f39c12", "border_color": "#f39c12"}]
    extra = [TagDefinition(f"Stato_{i}", f"ns=3;s=S{i}", DataType.INT16) for i in range(4)]
    s = _Scene(840, 70, extra)
    for i in range(4):
        s.add("multistate", 20 + i * 205, 10, 190, 50, f"Stato_{i}", states=states)
    done(s, "multistato.png", {"Stato_0": 0, "Stato_1": 1, "Stato_2": 2, "Stato_3": 7})

    s = _Scene(700, 220)
    s.add("rect", 20, 20, 100, 180, None, fill="#2b3036", line="#c8ced4", radius=8,
          anim={"fill": {"tag": "Tank_Level", "min": 0, "max": 100, "direction": "up", "color": "#3fa7ff"}})
    s.add("ellipse", 150, 30, 80, 80, None, fill="#2ecc40", line="#c8ced4")
    s.add("polygon", 260, 20, 120, 120, None, fill="#f5b041", line="#c8ced4",
          points=[[0.5, 0], [0.62, 0.38], [1, 0.5], [0.62, 0.62], [0.5, 1], [0.38, 0.62], [0, 0.5], [0.38, 0.38]])
    s.add("polygon", 400, 30, 120, 90, None, fill="#5a6470", line="#c8ced4",
          points=[[0, 0], [0.5, 0.5], [0, 1]], closed=True)
    s.add("polygon", 400, 30, 120, 90, None, fill="#5a6470", line="#c8ced4", points=[[1, 0], [0.5, 0.5], [1, 1]])
    s.add("line", 150, 150, 380, 50, None, line="#3fa7ff", line_width=6, arrow="end", points=[[0, 0], [0.4, 0], [0.4, 1], [1, 1]])
    s.add("rect", 560, 40, 120, 70, None, fill=None, line="#e74c3c", line_width=3, line_style="dash", radius=12)
    done(s, "forme.png")

    s = _Scene(720, 260)
    trend = None
    now = datetime.now(timezone.utc)
    from scada_core.models import Quality, TagValue
    for k in range(300, -1, -2):
        t = now - timedelta(seconds=k)
        s.bus.publish(TagValue("Tank_Level", 60 + 15 * math.sin(k / 40) + 3 * math.sin(k / 7), Quality.GOOD, t))
        s.bus.publish(TagValue("Temperature", 45 + 6 * math.cos(k / 60), Quality.GOOD, t))
    QApplication.processEvents()
    trend = s.add("trend", 10, 10, 700, 240, None, "Serbatoio", span_s=300, history=False,
                  series=[{"tag": "Tank_Level", "color": "#1abc9c"}, {"tag": "Temperature", "color": "#f5b041"}])
    s.save(out / "trend.png")
    made.append("trend.png")
    del trend

    from hmi.project import HmiProject
    project = HmiProject.load(FIXTURES / "hmi_project.json")
    s = _Scene(860, 70)
    titles = {page.id: page.title for page in project.pages}
    for i, page in enumerate(("motore", "serbatoio", "trend")):
        s.add("page_button", 20 + i * 150, 15, 140, 40, None, page=page).set_pages(titles, "serbatoio")
    s.add("macro_button", 480, 15, 170, 40, None, "Avvio sequenza", macro="avvio_motore").set_macros(
        {macro.id: macro for macro in project.macros})
    s.add("recipe_button", 670, 15, 170, 40, None, "", recipe="formato", action="load").set_recipes(
        {recipe.id: recipe.name for recipe in project.recipes})
    done(s, "pulsanti_navigazione.png")

    from scada_core.cameras import CameraHub, CameraSpec, set_hub  # telecamera simulata

    hub = CameraHub([CameraSpec("ingresso", url="sim", interval_s=0.2)])
    set_hub(hub)
    s = _Scene(380, 230)
    camera = s.add("camera", 20, 15, 340, 200, None, "Cancello ingresso", camera="ingresso")
    deadline = time.monotonic() + 5
    while camera.view.image.isNull() and time.monotonic() < deadline:
        camera.view.poll(force=True)   # la scena non è mostrata a schermo
        QApplication.processEvents()
        time.sleep(0.02)
    done(s, "telecamera.png")
    set_hub(None)
    hub.stop()

    ais = TagDefinition("AIS_Targets", "AIS.targets", DataType.STRING)
    s = _Scene(720, 420, [ais])
    s.add("ais_targets", 20, 10, 680, 400, "AIS_Targets", "Traffico AIS (simulazione di bordo)")
    done(s, "ais.png", {"AIS_Targets": _ais_snapshot()})
    return made


def finestre(out: Path) -> list[str]:
    """Finestra principale in esercizio e in modifica, sul progetto d'esempio."""
    from hmi.main_window import MainWindow
    from hmi.project import HmiProject
    from hmi.tag_bus import TagBus

    made: list[str] = []
    registry = _registry()
    bus = TagBus(lambda name, value: None)
    project = HmiProject.load(FIXTURES / "hmi_project.json")
    window = MainWindow(bus, registry, project, source_label="demo")
    window.resize(1000, 690)
    window.show()
    from scada_core.models import Quality, TagValue
    for name, value in _values().items():
        bus.publish(TagValue(name, value, Quality.GOOD))
    for _ in range(5):
        QApplication.processEvents()
    pixmap = window.grab()
    pixmap.save(str(out / "finestra_esercizio.png"))
    made.append("finestra_esercizio.png")

    window.set_edit_mode(True)
    window.resize(1240, 720)
    for _ in range(5):
        QApplication.processEvents()
    canvas = window.canvases[0]
    canvas.select(next(w for w in canvas.widgets if w.spec.id == "gauge_speed"))
    for _ in range(5):
        QApplication.processEvents()
    window.grab().save(str(out / "finestra_modifica.png"))
    made.append("finestra_modifica.png")
    window.set_edit_mode(False)
    window.close()
    return made


def genera(out: Path) -> list[str]:
    out.mkdir(parents=True, exist_ok=True)
    _app()
    from loguru import logger

    logger.remove()
    return oggetti(out) + finestre(out)


if __name__ == "__main__":
    print(genera(Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "build" / "manuale" / "img")))
