"""Logging strutturato con loguru; intercetta anche il `logging` standard (usato da asyncua)."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any

from loguru import logger

_FORMAT = "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan> | {message}"


class _InterceptHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            level: str | int = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno
        logger.opt(depth=6, exception=record.exc_info).log(level, "[{}] {}", record.name, record.getMessage())


def setup_logging(options: dict[str, Any] | None = None, *, base_dir: Path | None = None, component: str = "scada") -> None:
    """Configura i sink. Opzioni: level, file, rotation, retention, json, libraries_level."""
    options = options or {}
    level = str(options.get("level", "INFO")).upper()
    logger.remove()
    if sys.stderr is not None:  # None con pythonw.exe (HMI avviata da un collegamento su Windows)
        logger.add(sys.stderr, level=level, format=_FORMAT, backtrace=False, diagnose=False)

    file_option = options.get("file")
    if file_option:
        file_path = Path(str(file_option).replace("{component}", component))
        if not file_path.is_absolute() and base_dir is not None:
            file_path = base_dir / file_path
        file_path.parent.mkdir(parents=True, exist_ok=True)
        logger.add(
            file_path,
            level=level,
            rotation=options.get("rotation", "10 MB"),
            retention=options.get("retention", "30 days"),
            serialize=bool(options.get("json", False)),
            encoding="utf-8",
            enqueue=True,  # thread-safe: l'HMI logga da più thread
            backtrace=False,
            diagnose=False,
        )

    logging.basicConfig(handlers=[_InterceptHandler()], level=0, force=True)
    libraries_level = str(options.get("libraries_level", "WARNING")).upper()
    for name in ("asyncua", "aiomysql"):
        logging.getLogger(name).setLevel(libraries_level)
