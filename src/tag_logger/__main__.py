"""Logger standalone: `python -m tag_logger -c config/plant.yaml [--source mock] [--dry-run]`."""

from __future__ import annotations

import argparse
import asyncio
import sys

from loguru import logger

from scada_core.config import ConfigFile
from scada_core.errors import ConfigError
from scada_core.logging_setup import setup_logging
from scada_core.runtime import run_service
from scada_core.licensing import evaluate
from scada_core.sources import available_sources, create_source, load_registry

from . import build_logger_service


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m tag_logger", description="Registrazione storica dei tag su MariaDB")
    parser.add_argument("-c", "--config", default="config/plant.yaml")
    parser.add_argument("--source", choices=available_sources(), help="default: chiave 'source' della configurazione")
    parser.add_argument("--dry-run", action="store_true", help="stampa i record invece di scriverli su MariaDB")
    args = parser.parse_args(argv)

    try:
        config = ConfigFile.load(args.config)
        setup_logging(config.section("logging"), base_dir=config.base_dir, component="logger")
        registry = load_registry(config)
        status = evaluate(config, tags=len(registry))
        if not status.allows("storico"):
            logger.error("Licenza senza storico: registrazione su MariaDB non consentita ({})", status.summary())
            sys.exit(3)
        if not status.plc_allowed:
            logger.error("Licenza: comunicazione PLC non consentita, niente da registrare ({})", status.summary())
            sys.exit(3)
        source = create_source(args.source or config.data.get("source", "opcua"), registry, config)
        service = build_logger_service(source, config, registry, dry_run=args.dry_run)
    except ConfigError as exc:
        logger.error("Configurazione non valida: {}", exc)
        sys.exit(2)

    async def body(stop: asyncio.Event) -> int:
        await source.start()
        await service.start()
        try:
            await stop.wait()
        finally:
            await service.stop()
            await source.stop()
        return 0

    sys.exit(run_service(body))


if __name__ == "__main__":
    main()
