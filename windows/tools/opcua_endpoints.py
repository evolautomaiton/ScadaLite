"""Stampa "nome endpoint" per ogni connessione OPC UA (usato da scada.ps1 per status e attese)."""

import sys

from scada_core.config import ConfigFile
from scada_core.connections import driver_settings, load_connections

config = ConfigFile.load(sys.argv[1])
for spec in load_connections(config):
    if spec.driver == "opcua":
        print(spec.name, driver_settings(config, spec).get("endpoint", ""))
