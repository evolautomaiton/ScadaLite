"""Utilità per i processi a riga di comando: arresto pulito su SIGINT/SIGTERM (anche su Windows)."""

from __future__ import annotations

import asyncio
import signal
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


def run_service(body: Callable[[asyncio.Event], Awaitable[Any]]) -> int:
    """Esegue `body(stop_event)` finché non arriva un segnale di arresto. Restituisce l'exit code."""

    async def runner() -> Any:
        stop = asyncio.Event()
        install_stop_signals(stop)
        return await body(stop)

    try:
        result = asyncio.run(runner())
    except KeyboardInterrupt:
        logger.info("Interrotto dall'utente")
        return 130
    return int(result or 0)
