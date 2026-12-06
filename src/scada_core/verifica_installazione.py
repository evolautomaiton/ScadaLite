"""Verifica che tutte le librerie di scada-lite si importino (usato da installa.sh e installa.bat).

    python -m scada_core.verifica_installazione [--dev]

Stampa una riga per libreria con versione e scopo; codice di uscita = numero di librerie mancanti.
"""

from __future__ import annotations

import importlib
import importlib.metadata as metadata
import os
import sys

LIBRARIES = [  # modulo, distribuzione, a cosa serve
    ("asyncua", "asyncua", "OPC UA (Siemens S7-1500 e altri)"),
    ("pycomm3", "pycomm3", "Rockwell / Allen-Bradley EtherNet/IP"),
    ("serial", "pyserial", "Modbus RTU su porta seriale"),
    ("can", "python-can", "CAN bus / CANopen"),
    ("aiomysql", "aiomysql", "logger su MariaDB"),
    ("pymysql", "PyMySQL", "trend storici nell'HMI"),
    ("pandas", "pandas", "tabella tag da Excel/CSV"),
    ("openpyxl", "openpyxl", "file Excel"),
    ("yaml", "PyYAML", "configurazione"),
    ("loguru", "loguru", "log"),
    ("aiohttp", "aiohttp", "accesso remoto (HTTPS e WebSocket)"),
    ("segno", "segno", "accesso remoto (codice QR del TOTP)"),
    ("PySide6.QtWidgets", "PySide6-Essentials", "HMI"),
    ("PySide6.QtSvg", "PySide6-Essentials", "HMI (immagini SVG)"),
    ("plc_daemon", "scada-lite", "daemon e driver (Omron FINS e Modbus inclusi)"),
    ("hmi", "scada-lite", "HMI"),
    ("tag_logger", "scada-lite", "logger"),
    ("web_remote", "scada-lite", "accesso remoto"),
]
DEV_LIBRARIES = [("pytest", "pytest", "test"), ("pytest_asyncio", "pytest-asyncio", "test")]


def check(dev: bool = False) -> list[tuple[str, str | None, str, str]]:
    """(distribuzione, versione o None se manca, scopo, errore) per ogni libreria."""
    results = []
    for module, dist, purpose in LIBRARIES + (DEV_LIBRARIES if dev else []):
        try:
            importlib.import_module(module)
        except Exception as exc:
            results.append((dist, None, purpose, f"{type(exc).__name__}: {exc}"))
            continue
        try:
            version = metadata.version(dist)
        except metadata.PackageNotFoundError:
            version = "?"
        results.append((dist, version, purpose, ""))
    return results


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    color = sys.stdout.isatty() or os.environ.get("SCADA_COLORI") == "1"
    green, red, reset = ("\033[32m", "\033[31m", "\033[0m") if color else ("", "", "")
    ok_mark, bad_mark = ("✓", "✗") if (sys.stdout.encoding or "").lower().startswith("utf") else ("ok", "XX")
    missing = 0
    for dist, version, purpose, error in check("--dev" in args):
        if version is None:
            missing += 1
            print(f"   {red}{bad_mark}{reset} {dist:<20} {'manca':<10} {purpose}  ({error})")
        else:
            print(f"   {green}{ok_mark}{reset} {dist:<20} {version:<10} {purpose}")
    return min(missing, 100)


if __name__ == "__main__":
    sys.exit(main())
