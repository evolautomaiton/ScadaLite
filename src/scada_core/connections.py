"""Connessioni ai PLC (una per PLC o per driver), definite in `connections.yaml`.

    connections:
      - name: plc1
        driver: opcua
        description: S7-1500 linea 1
        endpoint: ${PLC_ENDPOINT:-opc.tcp://127.0.0.1:4840}
        poll_ms: 500
      - name: caldaia
        driver: opcua
        endpoint: opc.tcp://10.0.0.21:4840

Il file è indicato da `connections_file` in plant.yaml (default: `connections.yaml` accanto a
plant.yaml) ed è scritto dall'editor dei tag dell'HMI. Le impostazioni comuni di un driver
(sicurezza, timeout, riconnessione) restano nella sua sezione di plant.yaml (es. `opcua`) e
ogni connessione può sovrascriverle. Se il file non esiste vale la configurazione storica:
una sola connessione `plc` con il driver `source` e la sezione `opcua`.

Ogni tag indica la sua connessione nella colonna `connection` (vuota = la prima).
"""

from __future__ import annotations

import importlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml

from .config import ConfigFile, expand_env, load_structured_file, replace_file
from .errors import ConfigError
from .formulas import FUNCTION_HELP

LEGACY_NAME = "plc"
_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


@dataclass(frozen=True)
class DriverField:
    """Impostazione di una connessione mostrata dall'editor."""

    key: str
    label: str
    kind: str = "str"          # str | int | float | password | choice
    default: Any = None
    help: str = ""
    choices: tuple[str, ...] = ()


@dataclass(frozen=True)
class DriverInfo:
    name: str
    label: str
    address_help: str
    fields: tuple[DriverField, ...]
    address_validator: str = ""   # "modulo:funzione" (str) -> messaggio d'errore o ""
    example_address: str = ""
    probe: str = ""               # "modulo:funzione" (config, ConnectionSpec) -> descrizione; solleva se fallisce

    def probe_connection(self, config: ConfigFile, spec: "ConnectionSpec") -> str:
        """Prova di connessione con le impostazioni (anche non salvate) di `spec`."""
        if not self.probe:
            raise ConfigError(f"il driver {self.name} non prevede la prova di connessione")
        module, _, attr = self.probe.partition(":")
        expanded = ConnectionSpec(spec.name, spec.driver, spec.description, expand_env(dict(spec.settings)))
        return getattr(importlib.import_module(module), attr)(config, expanded)

    def validate_address(self, address: str) -> str:
        if not address.strip():
            return "indirizzo vuoto"
        if not self.address_validator:
            return ""
        module, _, attr = self.address_validator.partition(":")
        func: Callable[[str], str] = getattr(importlib.import_module(module), attr)
        return func(address)


CAN_INTERFACES = ("socketcan", "pcan", "kvaser", "ixxat", "vector", "slcan", "serial", "gs_usb", "usb2can", "virtual")

DRIVERS: dict[str, DriverInfo] = {
    "opcua": DriverInfo(
        "opcua",
        "OPC UA (S7-1500 e altri server OPC UA)",
        "NodeId OPC UA, es. ns=3;s=\"DB_HMI\".\"Motor_Start\" (S7-1500: ns=3;s=\"<DB>\".\"<variabile>\")",
        (
            DriverField("endpoint", "Endpoint", "str", None, "opc.tcp://indirizzo:porta (vuoto = quello della sezione opcua)"),
            DriverField("poll_ms", "Polling [ms]", "int", 500, "intervallo di aggiornamento dei tag (publishing interval)"),
            DriverField("username", "Utente", "str", None, "vuoto = anonimo"),
            DriverField("password", "Password", "password", None, "consigliato: ${VARIABILE} d'ambiente"),
            DriverField("timeout_s", "Timeout [s]", "float", 4.0),
            DriverField("timestamps", "Ora dei campioni", "choice", None,
                        "pc = ora di ricezione su questo PC (predefinita, consigliata); plc = ora del PLC, solo con orologio sincronizzato (NTP)",
                        ("", "pc", "plc")),
            DriverField("security_policy", "Sicurezza", "choice", None,
                        "vuoto = quella della sezione opcua di plant.yaml",
                        ("", "None", "Basic256Sha256", "Aes128Sha256RsaOaep", "Aes256Sha256RsaPss")),
        ),
        "plc_daemon.client:validate_node_id",
        'ns=3;s="DB_HMI"."Variabile"',
        "plc_daemon.client:probe_connection",
    ),
    "rockwell": DriverInfo(
        "rockwell",
        "Rockwell / Allen-Bradley EtherNet/IP (ControlLogix, CompactLogix, Micro800, SLC, MicroLogix)",
        "Logix e Micro800: nome del tag, es. Motor_Start, Program:MainProgram.Speed, Recipe.Temp, Values[3],"
        " Status.5 (bit di un DINT). SLC/MicroLogix: indirizzo del file dati, es. N7:0, F8:2, B3:0/5, T4:0.ACC",
        (
            DriverField("host", "Indirizzo IP", "str", None, "IP del PLC o del modulo EtherNet/IP (es. 192.168.1.10)"),
            DriverField("family", "Famiglia", "choice", "logix",
                        "logix = ControlLogix/CompactLogix · micro800 = Micro820/850/870 · slc = SLC 500/MicroLogix/PLC-5",
                        ("logix", "micro800", "slc")),
            DriverField("slot", "Slot CPU", "int", None, "ControlLogix: slot della CPU nel rack (vuoto = 0)"),
            DriverField("path", "Percorso CIP", "str", None, "facoltativo, sostituisce IP e slot: es. 10.0.0.5/bp/2/enet/192.168.1.20/bp/0"),
            DriverField("poll_ms", "Polling [ms]", "int", 500, "intervallo di lettura dei tag"),
            DriverField("timeout_s", "Timeout [s]", "float", 3.0),
        ),
        "plc_daemon.rockwell:validate_address",
        "Motor_Start",
        "plc_daemon.rockwell:probe_connection",
    ),
    "omron": DriverInfo(
        "omron",
        "Omron FINS (CJ, CS, CP, NJ/NX con variabili mappate in memoria)",
        "area e parola, es. D100, D100.05 (bit), CIO10.01 o 10.01, W20, H5, A200, E0_100 (banco EM 0),"
        " T5 / C5 (valore di timer e contatori), D200[20] (stringa di 20 caratteri)",
        (
            DriverField("host", "Indirizzo IP", "str", None, "IP del PLC o della scheda Ethernet (es. 192.168.250.1)"),
            DriverField("protocol", "Protocollo", "choice", "udp", "FINS su UDP (più comune) o TCP", ("udp", "tcp")),
            DriverField("port", "Porta", "int", 9600),
            DriverField("dest_node", "Nodo PLC", "int", None, "vuoto = ultimo numero dell'IP del PLC"),
            DriverField("source_node", "Nodo PC", "int", None, "vuoto = ultimo numero dell'IP di questo PC (UDP) o assegnato dal PLC (TCP)"),
            DriverField("dest_net", "Rete FINS", "int", 0, "0 = rete locale"),
            DriverField("word_order", "Ordine parole", "choice", "low_first",
                        "valori su 2-4 parole (DINT, REAL…): low_first = parola bassa al primo indirizzo (standard Omron)",
                        ("low_first", "high_first")),
            DriverField("poll_ms", "Polling [ms]", "int", 500, "intervallo di lettura dei tag"),
            DriverField("timeout_s", "Timeout [s]", "float", 2.0),
        ),
        "plc_daemon.fins:validate_address",
        "D100",
        "plc_daemon.omron:probe_connection",
    ),
    "modbus_tcp": DriverInfo(
        "modbus_tcp",
        "Modbus TCP (Modbus IP)",
        "HR100 (holding register), IR5 (input register), CO10 (coil), DI3 (discrete input), oppure Modicon 40001;"
        " HR10.3 (bit), HR200[20] (stringa), 2:HR10 (unit id 2)",
        (
            DriverField("host", "Indirizzo IP", "str", None, "IP del dispositivo o del gateway (es. 192.168.1.50)"),
            DriverField("port", "Porta", "int", 502),
            DriverField("unit_id", "Unit ID", "int", 1, "indirizzo del dispositivo (dietro un gateway: indirizzo RTU)"),
            DriverField("byte_order", "Ordine byte", "choice", "ABCD",
                        "valori a 32/64 bit: ABCD = standard, CDAB = parole scambiate (comune), BADC, DCBA", ("ABCD", "CDAB", "BADC", "DCBA")),
            DriverField("max_gap", "Unione letture", "int", 8, "registri vuoti accettati per unire due letture vicine (0 = mai)"),
            DriverField("write_function", "Scrittura registro", "choice", "auto", "auto = FC6 per un registro, FC16 per più · fc16 = sempre FC16", ("auto", "fc16")),
            DriverField("poll_ms", "Polling [ms]", "int", 500, "intervallo di lettura dei tag"),
            DriverField("timeout_s", "Timeout [s]", "float", 2.0),
        ),
        "plc_daemon.modbus:validate_address",
        "HR100",
        "plc_daemon.modbus:probe_connection",
    ),
    "modbus_rtu": DriverInfo(
        "modbus_rtu",
        "Modbus RTU (seriale RS-485/RS-232 o RTU su TCP)",
        "HR100 (holding register), IR5 (input register), CO10 (coil), DI3 (discrete input), oppure Modicon 40001;"
        " HR10.3 (bit), HR200[20] (stringa), 2:HR10 (dispositivo 2 sulla linea)",
        (
            DriverField("port", "Porta", "str", None, "seriale (/dev/ttyUSB0, COM3) o gateway RTU su TCP (tcp://192.168.1.60:4001)"),
            DriverField("baudrate", "Velocità", "choice", "9600", "bit/s", ("1200", "2400", "4800", "9600", "19200", "38400", "57600", "115200")),
            DriverField("parity", "Parità", "choice", "N", "N = nessuna, E = pari, O = dispari", ("N", "E", "O")),
            DriverField("stopbits", "Bit di stop", "choice", "1", "", ("1", "2")),
            DriverField("unit_id", "Unit ID", "int", 1, "indirizzo del dispositivo sulla linea (1-247)"),
            DriverField("byte_order", "Ordine byte", "choice", "ABCD",
                        "valori a 32/64 bit: ABCD = standard, CDAB = parole scambiate (comune), BADC, DCBA", ("ABCD", "CDAB", "BADC", "DCBA")),
            DriverField("max_gap", "Unione letture", "int", 8, "registri vuoti accettati per unire due letture vicine (0 = mai)"),
            DriverField("write_function", "Scrittura registro", "choice", "auto", "auto = FC6 per un registro, FC16 per più · fc16 = sempre FC16", ("auto", "fc16")),
            DriverField("delay_ms", "Pausa [ms]", "float", None, "pausa tra due richieste (vuoto = 3,5 caratteri)"),
            DriverField("poll_ms", "Polling [ms]", "int", 500, "intervallo di lettura dei tag"),
            DriverField("timeout_s", "Timeout [s]", "float", 1.0),
        ),
        "plc_daemon.modbus:validate_address",
        "HR100",
        "plc_daemon.modbus:probe_connection",
    ),
    "can": DriverInfo(
        "can",
        "CAN bus (frame grezzi: J1939, protocolli proprietari)",
        "ID del frame:byte, es. 0x181:0, 0x181:2.3 (bit 3 del byte 2), 0x18FF50E5:0 (ID esteso), 0x300:0[8] (stringa);"
        " i byte usati seguono il tipo del tag",
        (
            DriverField("interface", "Interfaccia", "choice", "socketcan", "adattatore CAN (python-can)", CAN_INTERFACES),
            DriverField("channel", "Canale", "str", None, "es. can0 (socketcan), PCAN_USBBUS1 (pcan), 0 (kvaser), COM5 (slcan)"),
            DriverField("bitrate", "Bitrate", "choice", "250000", "bit/s", ("10000", "20000", "50000", "100000", "125000", "250000", "500000", "800000", "1000000")),
            DriverField("byte_order", "Ordine byte", "choice", "little", "little = Intel (comune), big = Motorola", ("little", "big")),
            DriverField("rx_timeout_ms", "Timeout ricezione [ms]", "int", 0, "frame non ricevuto da più di… = tag BAD (0 = nessun controllo)"),
            DriverField("tx_cycle_ms", "Invio ciclico [ms]", "int", 0, "rinvia periodicamente i frame scritti (0 = solo alla scrittura)"),
            DriverField("poll_ms", "Controllo [ms]", "int", 500, "intervallo di controllo dei timeout"),
        ),
        "plc_daemon.canbus:validate_address",
        "0x181:0",
        "plc_daemon.canbus:probe_connection",
    ),
    "canopen": DriverInfo(
        "canopen",
        "CANopen (SDO, PDO, NMT, heartbeat)",
        "oggetto SDO indice:sotto-indice in esadecimale, es. 6041:00, 5/6064:00 (nodo 5), 6041:00.3 (bit), 1008:00[16];"
        " PDO/frame 0x185:0, 0x185:2.3; HB o 5/HB = stato NMT dall'heartbeat",
        (
            DriverField("interface", "Interfaccia", "choice", "socketcan", "adattatore CAN (python-can)", CAN_INTERFACES),
            DriverField("channel", "Canale", "str", None, "es. can0 (socketcan), PCAN_USBBUS1 (pcan), 0 (kvaser), COM5 (slcan)"),
            DriverField("bitrate", "Bitrate", "choice", "250000", "bit/s", ("10000", "20000", "50000", "100000", "125000", "250000", "500000", "800000", "1000000")),
            DriverField("node_id", "Nodo", "int", 1, "nodo CANopen predefinito per gli SDO (1-127)"),
            DriverField("nmt_start", "Avvio NMT", "choice", "no", "porta in operational il nodo o tutti i nodi alla connessione", ("no", "nodo", "tutti")),
            DriverField("sync_ms", "SYNC [ms]", "int", 0, "invia il SYNC ogni… (0 = non inviato: c'è già un master)"),
            DriverField("rx_timeout_ms", "Timeout PDO [ms]", "int", 0, "PDO non ricevuto da più di… = tag BAD (0 = nessun controllo)"),
            DriverField("tx_cycle_ms", "Invio ciclico [ms]", "int", 0, "rinvia periodicamente i PDO scritti (0 = solo alla scrittura)"),
            DriverField("poll_ms", "Polling SDO [ms]", "int", 500, "intervallo di lettura degli oggetti SDO"),
            DriverField("timeout_s", "Timeout SDO [s]", "float", 1.0),
        ),
        "plc_daemon.canbus:validate_canopen_address",
        "6041:00",
        "plc_daemon.canbus:probe_canopen",
    ),
    "nmea0183": DriverInfo(
        "nmea0183",
        "NMEA 0183 (GPS, bussola, ecoscandaglio, anemometro, multiplexer; sola lettura)",
        "frase.campo, es. RMC.lat, RMC.sog, GGA.altitude, HDT.heading, DPT.depth, MTW.temperature,"
        " MWV/R.speed (vento apparente; /T vero), RPM/E1.rpm, XDR/<nome> (trasduttore); GPRMC.lat solo dal talker GP;"
        " RMC:7 = 7° campo grezzo; AIS: AIS/NEAREST.distance, AIS/CPA.cpa, AIS/247123456.sog, AIS.count",
        (
            DriverField("port", "Porta", "str", None,
                        "seriale (/dev/ttyUSB0, COM3), tcp://host:porta (multiplexer, gateway Wi-Fi), udp://:10110 (ascolto UDP)"
                        " o sim (simulazione di bordo, anche AIS)"),
            DriverField("baudrate", "Velocità", "choice", "4800", "solo seriale: 4800 standard, 38400 per AIS e strumenti veloci",
                        ("4800", "9600", "19200", "38400", "57600", "115200")),
            DriverField("checksum", "Checksum", "choice", "optional",
                        "optional = verificato se presente · required = frasi senza checksum scartate", ("optional", "required")),
            DriverField("ais_timeout_min", "Validità AIS [min]", "int", 10, "bersaglio AIS non ricevuto da più di… = rimosso"),
            DriverField("cpa_horizon_min", "Orizzonte CPA [min]", "int", 60, "AIS/CPA considera i bersagli con TCPA entro…"),
            DriverField("rx_timeout_ms", "Timeout ricezione [ms]", "int", 5000, "dato non ricevuto da più di… = tag BAD (0 = nessun controllo)"),
            DriverField("poll_ms", "Controllo [ms]", "int", 500, "intervallo di controllo dei timeout"),
        ),
        "plc_daemon.nmea0183:validate_address",
        "RMC.lat",
        "plc_daemon.nmea0183:probe_connection",
    ),
    "nmea2000": DriverInfo(
        "nmea2000",
        "NMEA 2000 (bus CAN nautico: motori, serbatoi, batterie, strumenti; sola lettura)",
        "PGN.campo, es. 127488.rpm, 127488[1].rpm (istanza 1), 127489[0].oil_pressure, 127505[0].level, 127508[0].voltage,"
        " 128267.depth, 129025.lat, 130306[2].speed (vento apparente), 130312[instance=0,source=2].temperature;"
        " 127488@23.rpm solo dalla sorgente 23; 127488:1 = byte grezzo; AIS: AIS/NEAREST.distance, AIS/CPA.cpa, AIS.count",
        (
            DriverField("interface", "Interfaccia", "choice", "socketcan",
                        "adattatore CAN (python-can), ydraw = gateway in formato RAW (Yacht Devices YDWG-02, YDEN-02, YDNU-02)"
                        " o sim = simulazione di bordo (anche AIS)",
                        (*CAN_INTERFACES, "ydraw", "sim")),
            DriverField("channel", "Canale", "str", None,
                        "es. can0, PCAN_USBBUS1, COM5; con ydraw: tcp://192.168.4.1:1457, udp://:1456 o la porta seriale"),
            DriverField("bitrate", "Bitrate", "choice", "250000", "NMEA 2000 = 250000 bit/s (ignorato con ydraw)",
                        ("250000", "125000", "500000")),
            DriverField("fast_packet", "PGN fast-packet aggiuntivi", "str", None,
                        "PGN proprietari o non elencati trasmessi in più frame, separati da virgola"),
            DriverField("ais_timeout_min", "Validità AIS [min]", "int", 10, "bersaglio AIS non ricevuto da più di… = rimosso"),
            DriverField("cpa_horizon_min", "Orizzonte CPA [min]", "int", 60, "AIS/CPA considera i bersagli con TCPA entro…"),
            DriverField("rx_timeout_ms", "Timeout ricezione [ms]", "int", 5000, "dato non ricevuto da più di… = tag BAD (0 = nessun controllo)"),
            DriverField("poll_ms", "Controllo [ms]", "int", 500, "intervallo di controllo dei timeout"),
        ),
        "plc_daemon.nmea2000:validate_address",
        "127488.rpm",
        "plc_daemon.nmea2000:probe_connection",
    ),
    "derived": DriverInfo(
        "derived",
        "Tag calcolati (formule su altri tag: conversioni, scalature, calcoli)",
        "formula sugli altri tag, es. Tank_Raw * 0.1 + 2, (Temp_F - 32) / 1.8, scale(Level_Raw, 0, 27648, 0, 100),"
        " max(T1, T2), Motor_Running and not Alarm_Active; tag(\"Nome.con.punti\") per i nomi non semplici."
        " Funzioni: " + FUNCTION_HELP,
        (),
        "scada_core.formulas:validate_formula",
        "Altro_tag * 1.0",
    ),
    "mock": DriverInfo(
        "mock",
        "Simulato (senza PLC)",
        "qualunque testo: i valori sono generati dalla simulazione (sezione mock di plant.yaml)",
        (DriverField("poll_ms", "Aggiornamento [ms]", "int", 250),),
        example_address="sim",
    ),
}


def register_driver(info: DriverInfo) -> None:
    DRIVERS[info.name] = info


@dataclass
class ConnectionSpec:
    name: str
    driver: str = "opcua"
    description: str = ""
    settings: dict[str, Any] = field(default_factory=dict)

    @property
    def info(self) -> DriverInfo | None:
        return DRIVERS.get(self.driver)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"name": self.name, "driver": self.driver}
        if self.description:
            data["description"] = self.description
        data.update({k: v for k, v in self.settings.items() if v not in (None, "")})
        return data

    @classmethod
    def from_dict(cls, data: Any, where: str) -> "ConnectionSpec":
        if not isinstance(data, dict):
            raise ConfigError(f"{where}: ogni connessione deve essere una mappa")
        rest = dict(data)
        name = str(rest.pop("name", "") or "").strip()
        driver = str(rest.pop("driver", "opcua") or "opcua").strip().lower()
        description = str(rest.pop("description", "") or "")
        return cls(name, driver, description, rest)


def check_connections(specs: list[ConnectionSpec]) -> list[str]:
    problems = []
    seen: set[str] = set()
    if not specs:
        problems.append("serve almeno una connessione")
    for spec in specs:
        if not spec.name or not _NAME_RE.match(spec.name):
            problems.append(f"nome connessione {spec.name!r} non valido (lettere, cifre, _ . -)")
        elif spec.name in seen:
            problems.append(f"connessione duplicata {spec.name!r}")
        seen.add(spec.name)
        if spec.driver not in DRIVERS:
            problems.append(f"{spec.name}: driver {spec.driver!r} sconosciuto (disponibili: {', '.join(DRIVERS)})")
        elif spec.driver == "opcua":
            endpoint = str(spec.settings.get("endpoint") or "")  # vuoto = quello della sezione opcua
            if endpoint and not endpoint.startswith(("opc.tcp://", "${")):
                problems.append(f"{spec.name}: endpoint {endpoint!r} non valido (atteso opc.tcp://host:porta)")
        elif spec.driver in ("rockwell", "omron", "modbus_tcp") and not (spec.settings.get("host") or spec.settings.get("path")):
            problems.append(f"{spec.name}: manca l'indirizzo IP del PLC")
        elif spec.driver == "modbus_rtu" and not spec.settings.get("port"):
            problems.append(f"{spec.name}: manca la porta seriale")
        elif spec.driver in ("can", "canopen", "nmea2000") and not spec.settings.get("interface"):
            problems.append(f"{spec.name}: manca l'interfaccia CAN")
        elif spec.driver == "nmea0183" and not spec.settings.get("port"):
            problems.append(f"{spec.name}: manca la porta (seriale, tcp://host:porta o udp://:porta)")
        poll = spec.settings.get("poll_ms")
        if poll not in (None, ""):
            try:
                if int(poll) < 10:
                    raise ValueError
            except (TypeError, ValueError):
                problems.append(f"{spec.name}: poll_ms deve essere un intero >= 10")
    return problems


def connections_path(config: ConfigFile) -> Path:
    path = config.resolve(config.data.get("connections_file") or "connections.yaml")
    assert path is not None
    return path


def load_connections(config: ConfigFile, *, raw: bool = False) -> list[ConnectionSpec]:
    """Connessioni configurate. `raw=True` lascia le `${VAR}` non espanse (per l'editor)."""
    path = connections_path(config)
    if not path.exists():
        return [ConnectionSpec(LEGACY_NAME, str(config.data.get("source", "opcua")), "connessione della sezione opcua")]
    data = load_structured_file(path)
    if not raw:
        data = expand_env(data)
    items = data.get("connections") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ConfigError(f"{path}: atteso 'connections:' con un elenco di connessioni")
    specs = [ConnectionSpec.from_dict(item, f"{path}: connessione #{i + 1}") for i, item in enumerate(items)]
    problems = check_connections(specs)
    if problems:
        raise ConfigError(f"{path}: " + "; ".join(problems))
    return specs


HEADER = """\
# Connessioni ai PLC. Scritto dall'HMI (Modifica > Tag e connessioni), modificabile anche a mano.
# Le impostazioni comuni di ogni driver (sicurezza, riconnessione...) sono in plant.yaml.
# Le password si possono indicare come ${VARIABILE} d'ambiente, così non restano in chiaro.
"""


def save_connections(path: Path, specs: list[ConnectionSpec]) -> Path:
    problems = check_connections(specs)
    if problems:
        raise ConfigError("; ".join(problems))
    text = HEADER + yaml.safe_dump({"connections": [s.to_dict() for s in specs]}, sort_keys=False, allow_unicode=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    replace_file(tmp, path)
    return path


def driver_settings(config: ConfigFile, spec: ConnectionSpec) -> dict[str, Any]:
    """Impostazioni effettive: sezione del driver in plant.yaml + quelle della connessione."""
    merged = dict(config.section(spec.driver)) if isinstance(config.data.get(spec.driver), dict) else {}
    for key, value in spec.settings.items():
        if value in (None, ""):
            continue
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = {**merged[key], **value}
        else:
            merged[key] = value
    return merged
