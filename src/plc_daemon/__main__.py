"""Daemon PLC.

    python -m plc_daemon run   -c config/plant.yaml [--source mock] [--no-logger] [--dry-run] [--watch]
    python -m plc_daemon read  -c config/plant.yaml Tank_Level Motor_Running
    python -m plc_daemon write -c config/plant.yaml Speed_Setpoint 1200
    python -m plc_daemon list  -c config/plant.yaml

`run` mantiene le connessioni ai PLC (una per connessione di connections.yaml) e, se
`logger.enabled`, esegue nello stesso processo la registrazione su MariaDB. Se la tabella tag o
le connessioni cambiano (es. salvate dall'editor dell'HMI) il daemon le ricarica da solo; una
configurazione non valida viene segnalata nel log e resta in uso la precedente.
`read`/`write`/`list` servono in messa in servizio.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from loguru import logger

from scada_core.config import ConfigFile
from scada_core.errors import ConfigError, ScadaError
from scada_core.interfaces import TagSource
from scada_core.licensing import TICK_S, evaluate, license_path
from scada_core.logging_setup import setup_logging
from scada_core.models import TagValue
from scada_core.runtime import run_service
from scada_core.connections import connections_path
from scada_core.sources import available_sources, build_source, load_registry

RELOAD_CHECK_S = 2.0


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-c", "--config", default="config/plant.yaml")
    common.add_argument("--source", choices=available_sources(), help="un unico driver per tutti i tag (default: connections.yaml)")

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
            alarm = " [allarme]" if tag.alarm.enabled else ""
            print(f"{rw}  {tag.name:<24} {tag.connection or '-':<10} {tag.data_type.siemens_name:<6} {tag.node_id}  {tag.description}{alarm}")
        return

    status = evaluate(config, tags=len(registry))
    logger.info("{}", status.summary())
    if args.command in ("read", "write") and not status.plc_allowed:
        logger.error("Licenza: comunicazione PLC non consentita ({})", status.summary())
        sys.exit(3)
    try:
        source = build_source(registry, config, args.source, plc_allowed=status.plc_allowed)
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

    use_logger = not getattr(args, "no_logger", True) and config.section("logger").get("enabled", True)

    def make_service(src: TagSource, reg):  # type: ignore[no-untyped-def]
        if not use_logger:
            return None
        if not status.allows("storico"):
            logger.warning("Licenza senza storico: registrazione su MariaDB disattivata")
            return None
        if not status.plc_allowed:   # mai dati simulati nello storico di un impianto vero
            logger.warning("PLC non consentiti dalla licenza: dati simulati, registrazione su MariaDB disattivata")
            return None
        from tag_logger import build_logger_service

        return build_logger_service(src, config, reg, dry_run=args.dry_run)

    watched = [config.tags_file, connections_path(config), license_path(config)]

    def stamp() -> tuple[float | None, ...]:
        return tuple(p.stat().st_mtime if p.exists() else None for p in watched)

    async def wait_for_change(stop: asyncio.Event, last: tuple[float | None, ...]):  # type: ignore[no-untyped-def]
        """Attende lo stop (None) o una nuova configurazione valida (registry, sorgente, servizio).
        Ricarica anche quando cambia la licenza o una licenza a tempo scade."""
        nonlocal status
        loop = asyncio.get_running_loop()
        next_tick = loop.time() + TICK_S
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=RELOAD_CHECK_S)
                return None, last
            except asyncio.TimeoutError:
                pass
            expired = False
            if loop.time() >= next_tick:
                next_tick = loop.time() + TICK_S
                expired = status.tick()
            current = stamp()
            if current == last and not expired:
                continue
            last = current
            await asyncio.sleep(0.5)  # salvataggio eventualmente ancora in corso
            try:
                new_registry = load_registry(config)
                status = evaluate(config, tags=len(new_registry))
                logger.info("{}", status.summary())
                new_source = build_source(new_registry, config, args.source, plc_allowed=status.plc_allowed)
                new_service = make_service(new_source, new_registry)
            except ConfigError as exc:
                logger.error("Tabella tag/connessioni modificata ma non valida, resta in uso la precedente: {}", exc)
                continue
            return (new_registry, new_source, new_service), stamp()
        return None, last

    async def do_run(stop: asyncio.Event) -> int:
        current_registry, current_source = registry, source
        service = make_service(current_source, current_registry)
        last = stamp()
        while True:
            await current_source.start()
            if args.watch:
                for name in current_registry.names():
                    current_source.subscribe(name, lambda v: logger.info("{}", _format(v)))
            if service is not None:
                await service.start()
            logger.info("Daemon avviato ({} tag). Ctrl+C per terminare.", len(current_registry))
            try:
                change, last = await wait_for_change(stop, last)
            finally:
                if service is not None:
                    await service.stop()
                await current_source.stop()
            if change is None:
                return 0
            current_registry, current_source, service = change
            logger.info("Configurazione tag ricaricata: {} tag", len(current_registry))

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
