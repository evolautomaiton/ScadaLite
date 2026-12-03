"""HMI: `python -m hmi -c config/plant.yaml [--source mock] [--project file.json] [--edit]`."""

from __future__ import annotations

import argparse
import sys

from loguru import logger

from scada_core.config import ConfigFile
from scada_core.errors import ConfigError
from scada_core.logging_setup import setup_logging
from scada_core.sources import available_sources, create_source, load_registry


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m hmi", description="HMI configurabile")
    parser.add_argument("-c", "--config", default="config/plant.yaml")
    parser.add_argument("--source", choices=available_sources(), help="default: chiave 'source' della configurazione")
    parser.add_argument("--project", help="default: hmi.project della configurazione")
    parser.add_argument("--edit", action="store_true", help="apre direttamente in modalità modifica")
    args = parser.parse_args(argv)

    # Import di Qt solo qui: `--help` funziona anche senza PySide6 installato.
    from PySide6.QtWidgets import QApplication

    from .bridge import SourceBridge
    from .main_window import MainWindow
    from .project import HmiProject
    from .tag_bus import TagBus

    try:
        config = ConfigFile.load(args.config)
        setup_logging(config.section("logging"), base_dir=config.base_dir, component="hmi")
        registry = load_registry(config)
        project_path = config.resolve(args.project) if args.project else config.resolve(config.section("hmi").get("project"))
        if project_path is None:
            raise ConfigError("nessun progetto HMI: usa --project o la chiave hmi.project")
        project = HmiProject.load(project_path)
        source_kind = args.source or config.data.get("source", "opcua")
        source = create_source(source_kind, registry, config)
    except ConfigError as exc:
        logger.error("Configurazione non valida: {}", exc)
        sys.exit(2)

    app = QApplication(sys.argv[:1])
    app.setApplicationName("scada-lite HMI")
    bus = TagBus()
    bridge = SourceBridge(source, bus)
    bridge.start(project.tag_names())

    window = MainWindow(
        bus,
        registry,
        project,
        source_label=source_kind.upper(),
        on_project_loaded=lambda p: bridge.ensure_subscribed(p.tag_names()),
    )
    window.resize(min(project.canvas.width + 40, 1600), min(project.canvas.height + 90, 1000))
    window.show()
    if args.edit:
        window.set_edit_mode(True)
    try:
        code = app.exec()
    finally:
        bridge.stop()
    sys.exit(code)


if __name__ == "__main__":
    main()
