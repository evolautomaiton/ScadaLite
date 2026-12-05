"""Utilità per i processi a riga di comando: arresto pulito su SIGINT/SIGTERM (anche su Windows).

Su Windows un processo in background non riceve segnali: chi lo avvia può indicare un file di
arresto con la variabile d'ambiente `SCADA_STOP_FILE`; quando il file compare il processo si
ferma in modo ordinato (il logger svuota la coda) e cancella il file.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from pathlib import Path
from typing import Any, Awaitable, Callable

from loguru import logger


def install_stop_signals(stop: asyncio.Event) -> None:
    """Su POSIX collega SIGINT/SIGTERM all'evento. Su Windows `add_signal_handler` non esiste:
    Ctrl+C arriva come KeyboardInterrupt ed è gestito da `run_service`."""
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass


STOP_FILE_ENV = "SCADA_STOP_FILE"
STOP_FILE_POLL_S = 0.5


async def watch_stop_file(stop: asyncio.Event, path: str | os.PathLike[str] | None = None) -> None:
    """Imposta `stop` quando compare il file di arresto (default: `$SCADA_STOP_FILE`)."""
    target = path or os.environ.get(STOP_FILE_ENV)
    if not target:
        return
    file = Path(target)
    with contextlib.suppress(OSError):
        file.unlink()  # file rimasto da un arresto precedente
    while not stop.is_set():
        if file.exists():
            logger.info("Richiesta di arresto ({})", file)
            with contextlib.suppress(OSError):
                file.unlink()
            stop.set()
            return
        await asyncio.sleep(STOP_FILE_POLL_S)


def run_service(body: Callable[[asyncio.Event], Awaitable[Any]]) -> int:
    """Esegue `body(stop_event)` finché non arriva un segnale di arresto. Restituisce l'exit code."""

    async def runner() -> Any:
        stop = asyncio.Event()
        install_stop_signals(stop)
        watcher = asyncio.create_task(watch_stop_file(stop))
        try:
            return await body(stop)
        finally:
            watcher.cancel()

    try:
        result = asyncio.run(runner())
    except KeyboardInterrupt:
        logger.info("Interrotto dall'utente")
        return 130
    return int(result or 0)
