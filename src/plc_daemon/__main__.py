"""Daemon PLC.

    python -m plc_daemon run   -c config/plant.yaml [--source mock] [--no-logger] [--dry-run] [--watch]
    python -m plc_daemon read  -c config/plant.yaml Tank_Level Motor_Running
    python -m plc_daemon write -c config/plant.yaml Speed_Setpoint 1200
    python -m plc_daemon list  -c config/plant.yaml

`run` mantiene la connessione al PLC e, se `logger.enabled`, esegue nello stesso processo la
registrazione su MariaDB. `read`/`write`/`list` servono in messa in servizio.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from loguru import logger

from scada_core.config import ConfigFile
from scada_core.errors import ConfigError, ScadaError
from scada_core.interfaces import TagSource
from scada_core.logging_setup import setup_logging
from scada_core.models import TagValue
from scada_core.runtime import run_service
from scada_core.sources import available_sources, create_source, load_registry


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-c", "--config", default="config/plant.yaml")
    common.add_argument("--source", choices=available_sources(), help="default: chiave 'source' della configurazione")

    parser = argparse.ArgumentParser(prog="python -m plc_daemon", description="Daemon OPC UA")
    sub = parser.add_subparsers(dest="command")
    run = sub.add_parser("run", parents=[common], help="avvia il daemon (default)")
    run.add_argument("--no-logger", action="store_true", help="non avviare la registrazione su DB")
    run.add_argument("--dry-run", action="store_true", help="logger su console invece che su MariaDB")
    run.add_argument("--watch", action="store_true", help="stampa ogni variazione di tutti i tag")
    read = sub.add_parser("read", parents=[common], help="legge uno o più tag")
    read.add_argument("names", nargs="+")
    write = sub.add_parser("write", parents=[common], help="scrive un tag (solo writable)")
    write.add_argument("name")
    write.add_argument("value")
    sub.add_parser("list", parents=[common], help="elenca i tag configurati")
    return parser


def _format(value: TagValue) -> str:
    status = f" ({value.status})" if value.status else ""
    return f"{value.name} = {value.value!r} [{value.quality.value}{status}] @ {value.timestamp.isoformat()}"


async def _connect_once(source: TagSource, timeout: float = 10.0) -> None:
    await source.start()
    if not await source.wait_connected(timeout):
        await source.stop()
        raise ScadaError(f"connessione non riuscita entro {timeout:.0f} s")


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0].startswith("-") and argv[0] not in ("-h", "--help"):
        argv.insert(0, "run")
    args = _parser().parse_args(argv)

    try:
        config = ConfigFile.load(args.config)
        setup_logging(config.section("logging"), base_dir=config.base_dir, component="daemon")
        registry = load_registry(config)
    except ConfigError as exc:
        logger.error("Configurazione non valida: {}", exc)
        sys.exit(2)

    if args.command == "list":
        for tag in registry:
            rw = "RW" if tag.writable else "R "
            print(f"{rw}  {tag.name:<24} {tag.data_type.value:<8} {tag.node_id}  {tag.description}")
        return

    try:
        source = create_source(args.source or config.data.get("source", "opcua"), registry, config)
    except ConfigError as exc:
        logger.error("Configurazione non valida: {}", exc)
        sys.exit(2)

    async def do_read(stop: asyncio.Event) -> int:
        await _connect_once(source)
        try:
            for name in args.names:
                print(_format(await source.read_tag(name)))
        finally:
            await source.stop()
        return 0

    async def do_write(stop: asyncio.Event) -> int:
        await _connect_once(source)
        try:
            await source.write_tag(args.name, args.value)
            print(_format(await source.read_tag(args.name)))
        finally:
            await source.stop()
        return 0

    async def do_run(stop: asyncio.Event) -> int:
        service = None
        if not args.no_logger and config.section("logger").get("enabled", True):
            from tag_logger import build_logger_service

            service = build_logger_service(source, config, registry, dry_run=args.dry_run)
        await source.start()
        if args.watch:
            for name in registry.names():
                source.subscribe(name, lambda v: logger.info("{}", _format(v)))
        if service is not None:
            await service.start()
        logger.info("Daemon avviato. Ctrl+C per terminare.")
        try:
            await stop.wait()
        finally:
            if service is not None:
                await service.stop()
            await source.stop()
        return 0

    body = {"run": do_run, "read": do_read, "write": do_write}[args.command]

    async def guarded(stop: asyncio.Event) -> int:
        try:
            return await body(stop)
        except (ScadaError, ConfigError) as exc:
            logger.error("{}", exc)
            return 1

    sys.exit(run_service(guarded))


if __name__ == "__main__":
    main()
