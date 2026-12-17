"""HMI: `python -m hmi -c config/plant.yaml [--source mock] [--project file.json] [--edit]`."""

from __future__ import annotations

import argparse
import sys

from loguru import logger

from scada_core.config import ConfigFile
from scada_core.errors import ConfigError
from scada_core.logging_setup import setup_logging
from scada_core.sources import available_sources


def build_history(config: ConfigFile):  # type: ignore[no-untyped-def]
    """Storico per i trend: sezione `mariadb`, con eventuali sovrascritture in `hmi.database`
    (es. un utente di sola lettura). `hmi.history: false` lo disattiva."""
    from .history import DbSettings, MariaDBHistory

    hmi = config.section("hmi")
    if not hmi.get("history", True):
        return None
    settings = {**config.section("mariadb"), **(hmi.get("database") or {})}
    return MariaDBHistory(DbSettings.from_dict(settings))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m hmi", description="HMI configurabile")
    parser.add_argument("-c", "--config", default="config/plant.yaml")
    parser.add_argument("--source", choices=available_sources(), help="un unico driver per tutti i tag (default: connections.yaml)")
    parser.add_argument("--project", help="default: hmi.project della configurazione")
    parser.add_argument("--edit", action="store_true", help="apre direttamente in modalità modifica")
    args = parser.parse_args(argv)

    # Import di Qt solo qui: `--help` funziona anche senza PySide6 installato.
    from PySide6.QtWidgets import QApplication

    from .main_window import MainWindow
    from .project import HmiProject
    from .runtime import HmiRuntime
    from .tag_bus import TagBus

    app = QApplication(sys.argv[:1])
    app.setApplicationName("scada-lite HMI")
    bus = TagBus()
    try:
        config = ConfigFile.load(args.config)
        setup_logging(config.section("logging"), base_dir=config.base_dir, component="hmi")
        project_path = config.resolve(args.project) if args.project else config.resolve(config.section("hmi").get("project"))
        if project_path is None:
            raise ConfigError("nessun progetto HMI: usa --project o la chiave hmi.project")
        project = HmiProject.load(project_path)
        runtime = HmiRuntime(config, bus, args.source)
    except ConfigError as exc:
        logger.error("Configurazione non valida: {}", exc)
        sys.exit(2)

    from scada_core.cameras import CameraHub, load_cameras, set_hub

    try:
        cameras = load_cameras(config)
    except ConfigError as exc:
        logger.error("Telecamere non caricate: {}", exc)
        cameras = []
    camera_hub = CameraHub(cameras)
    set_hub(camera_hub)
    logger.info("{}", runtime.license.summary())
    bus.history = build_history(config) if runtime.license.allows("storico") else None
    runtime.start(project.tag_names())

    window = MainWindow(
        bus,
        runtime.registry,
        project,
        source_label=runtime.label,
        on_project_loaded=lambda p: runtime.subscribe(p.tag_names()),
        tag_config=runtime.tag_config,
        on_tags_saved=runtime.reload,
        subscribe_tags=runtime.subscribe,
        license_status=lambda: runtime.license,
    )
    window.resize(min(project.canvas.width + 40, 1600), min(project.canvas.height + 90, 1000))
    window.show()
    if args.edit:
        window.set_edit_mode(True)

    from PySide6.QtCore import QTimer

    from scada_core.licensing import TICK_S

    def tick_license() -> None:   # licenza a tempo: ore di utilizzo e scadenza
        if runtime.tick_license():
            window.set_registry(runtime.registry)
            window.refresh_license()

    license_timer = QTimer(window)
    license_timer.timeout.connect(tick_license)
    license_timer.start(TICK_S * 1000)
    try:
        code = app.exec()
    finally:
        camera_hub.stop()
        runtime.stop()
    sys.exit(code)


if __name__ == "__main__":
    main()
