#!/usr/bin/env bash
# Avvio comodo di scada-lite: PLC simulato (facoltativo), daemon+logger, HMI.
#
#   ./scada.sh start [opzioni]   avvia i componenti in background (quelli già attivi non si duplicano)
#   ./scada.sh stop              ferma tutto
#   ./scada.sh restart [opz.]    stop + start
#   ./scada.sh status            stato dei processi, OPC UA e MariaDB
#   ./scada.sh logs [comp.]      segue i log (daemon | hmi | sim; default: tutti)
#   ./scada.sh remoto            finestra «Gestione remota» (utenti e servizio di accesso remoto)
#   ./scada.sh licenza [attiva FILE]   licenza in uso e codice richiesta di questo PC
#
# Opzioni di start:
#   --demo       PLC simulato + logger in dry-run (nessun PLC né MariaDB necessari)
#   --sim        avvia anche il PLC simulato OPC UA
#   --dry-run    il logger stampa i record invece di scriverli su MariaDB
#   --no-logger  daemon senza logger
#   --no-hmi     non avvia l'HMI (server headless)
#   --edit       apre l'HMI in modalità modifica
#   -c FILE      configurazione (default: config/plant.yaml)
#
# Variabili d'ambiente utili: PLC_ENDPOINT, PLC_USER, PLC_PASSWORD, DB_HOST, DB_USER, DB_PASSWORD.
# Si possono scrivere anche in config/ambiente.env (NOME=valore, una per riga): quelle già
# definite nell'ambiente hanno la precedenza.

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"
LOG_DIR="$ROOT/logs"
CONFIG="config/plant.yaml"

# cartella dei log configurata in plant.yaml (logging.file; menu Impostazioni dell'HMI):
# anche i log della console vanno lì, così si possono tenere su un disco diverso da quello di sistema
resolve_log_dir() {
    local dir
    if [[ -x "$PY" ]] && dir="$(PYTHONPATH="$ROOT/src" "$PY" -m scada_core.log_paths -c "$CONFIG" 2>/dev/null)" && [[ -n "$dir" ]]; then
        LOG_DIR="$dir"
    fi
    mkdir -p "$LOG_DIR"
}

if [[ -t 1 ]]; then
    GREEN=$'\e[32m' RED=$'\e[31m' YELLOW=$'\e[33m' BOLD=$'\e[1m' RESET=$'\e[0m'
else
    GREEN="" RED="" YELLOW="" BOLD="" RESET=""
fi
info() { echo "${GREEN}●${RESET} $*"; }
warn() { echo "${YELLOW}▲${RESET} $*"; }
fail() { echo "${RED}✗${RESET} $*" >&2; }

# Componenti: nome -> modulo Python. Si riconoscono dalla riga di comando, quindi anche i
# processi avviati a mano (python -m ...) vengono visti da status/stop.
declare -A MODULE=([sim]="plc_daemon.simulator" [daemon]="plc_daemon run" [hmi]="hmi")
declare -A LABEL=([sim]="PLC simulato" [daemon]="Daemon + logger" [hmi]="HMI")
ORDER=(sim daemon hmi)

pids_of() {  # solo l'interprete Python, non le shell che contengono la stessa stringa
    pgrep -f "^[^ ]*python[0-9.]* -m ${MODULE[$1]}( |\$)" || true
}

# host e porta da un URL tipo opc.tcp://host:4840
endpoint_host_port() {
    local url="${PLC_ENDPOINT:-opc.tcp://127.0.0.1:4840}"
    url="${url#*://}"; url="${url%%/*}"
    echo "${url%%:*} ${url##*:}"
}

plc_endpoints() {  # "etichetta nome host:porta" per ogni connessione a un PLC (connections.yaml)
    PYTHONPATH="$ROOT/src" "$PY" - "$CONFIG" <<'PYEOF' 2>/dev/null
import sys
from scada_core.config import ConfigFile
from scada_core.connections import driver_settings, load_connections
config = ConfigFile.load(sys.argv[1])
for spec in load_connections(config):
    s = driver_settings(config, spec)
    if spec.driver == "opcua":
        hp = str(s.get("endpoint", "")).split("://", 1)[-1].split("/", 1)[0]
        print("OPC-UA", spec.name, hp)
    elif spec.driver == "rockwell":
        host = str(s.get("host") or str(s.get("path", "")).split("/", 1)[0])
        print("Rockwell", spec.name, f"{host}:44818")
    elif spec.driver == "omron":
        proto = "TCP" if str(s.get("protocol", "udp")).lower() == "tcp" else "UDP"
        print(f"Omron-{proto}", spec.name, f"{s.get('host', '')}:{s.get('port') or 9600}")
    elif spec.driver == "modbus_tcp":
        print("Modbus-TCP", spec.name, f"{s.get('host', '')}:{s.get('port') or 502}")
    elif spec.driver == "modbus_rtu":
        port = str(s.get("port", ""))
        print("Modbus-RTU", spec.name, port[6:] if port.lower().startswith("tcp://") else f"serial:{port}")
    elif spec.driver in ("can", "canopen"):
        print("CANopen" if spec.driver == "canopen" else "CAN", spec.name, f"bus:{s.get('interface', '')}:{s.get('channel', '')}")
    elif spec.driver in ("nmea0183", "nmea2000"):
        kind = "NMEA-0183" if spec.driver == "nmea0183" else "NMEA-2000"
        where = str(s.get("port") if spec.driver == "nmea0183" else s.get("channel") or "")
        if spec.driver == "nmea2000" and str(s.get("interface", "")).lower() != "ydraw":
            print(kind, spec.name, f"bus:{s.get('interface', '')}:{where}")
        elif where.lower().startswith("tcp://"):
            print(kind, spec.name, where[6:].rstrip("/"))
        elif where.lower().startswith("udp://"):
            print(kind, spec.name, f"bus:{where}")
        else:
            print(kind, spec.name, f"serial:{where}")
PYEOF
}

port_open() { timeout 1 bash -c "</dev/tcp/$1/$2" 2>/dev/null; }

load_env_file() {  # variabili da config/ambiente.env (NOME=valore); quelle già definite hanno la precedenza
    local file line name value
    file="$(dirname "$CONFIG")/ambiente.env"
    [[ -f "$file" ]] || return 0
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line%$'\r'}"
        [[ "$line" =~ ^[[:space:]]*([A-Za-z_][A-Za-z0-9_]*)[[:space:]]*=(.*)$ ]] || continue
        name="${BASH_REMATCH[1]}"
        value="${BASH_REMATCH[2]}"
        value="${value#"${value%%[![:space:]]*}"}"; value="${value%"${value##*[![:space:]]}"}"
        if [[ ${#value} -ge 2 && ( ( "$value" == \"*\" ) || ( "$value" == \'*\' ) ) ]]; then value="${value:1:${#value}-2}"; fi
        [[ -z "${!name+x}" ]] && export "$name=$value"
    done <"$file"
    return 0
}

start_component() {  # start_component nome argomenti...
    local name="$1"; shift
    if [[ -n "$(pids_of "$name")" ]]; then
        info "${LABEL[$name]} già attivo (PID $(echo $(pids_of "$name")))"
        return 0
    fi
    local log="$LOG_DIR/$name.console.log"
    nohup "$PY" -m ${MODULE[$name]} -c "$CONFIG" "$@" >"$log" 2>&1 &
    local pid=$!
    sleep 1
    if kill -0 "$pid" 2>/dev/null; then
        info "${LABEL[$name]} avviato (PID $pid) — log: $log"
    else
        fail "${LABEL[$name]} non è partito. Ultime righe di $log:"
        tail -n 15 "$log" >&2
        return 1
    fi
}

cmd_start() {
    local sim=0 hmi=1 daemon_args=() hmi_args=()
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --demo) sim=1; daemon_args+=(--dry-run) ;;
            --sim) sim=1 ;;
            --dry-run) daemon_args+=(--dry-run) ;;
            --no-logger) daemon_args+=(--no-logger) ;;
            --no-hmi) hmi=0 ;;
            --edit) hmi_args+=(--edit) ;;
            -c) CONFIG="$2"; shift ;;
            *) fail "opzione sconosciuta: $1"; exit 2 ;;
        esac
        shift
    done
    [[ -x "$PY" ]] || { fail "ambiente Python mancante: lanciare ./installa.sh"; exit 1; }
    [[ -f "$CONFIG" ]] || { fail "configurazione non trovata: $CONFIG"; exit 1; }
    load_env_file
    resolve_log_dir

    read -r host port < <(endpoint_host_port)
    if (( sim )); then
        start_component sim || exit 1
    fi
    # attesa del server OPC UA (il simulatore impiega qualche secondo ad aprire la porta)
    local i
    for i in $(seq 1 15); do port_open "$host" "$port" && break; sleep 1; done
    if ! port_open "$host" "$port"; then
        warn "OPC UA $host:$port non raggiungibile: il daemon riproverà a collegarsi (usa --sim o --demo per il PLC simulato)"
    fi

    if [[ -z "$(pids_of daemon)" && ! " ${daemon_args[*]} " =~ " --dry-run " && ! " ${daemon_args[*]} " =~ " --no-logger " ]]; then
        if ! port_open "${DB_HOST:-127.0.0.1}" 3306; then
            warn "MariaDB ${DB_HOST:-127.0.0.1}:3306 non raggiungibile: i record restano in coda finché non torna (oppure usa --dry-run)"
        fi
    fi
    start_component daemon "${daemon_args[@]}" || exit 1

    if (( hmi )); then
        if [[ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]]; then
            warn "nessun display grafico: HMI non avviata"
        else
            start_component hmi "${hmi_args[@]}" || exit 1
        fi
    fi
}

cmd_stop() {
    local name pids any=0
    for name in hmi daemon sim; do  # ordine inverso all'avvio
        pids="$(pids_of "$name")"
        [[ -z "$pids" ]] && continue
        any=1
        kill $pids 2>/dev/null
        for _ in $(seq 1 20); do [[ -z "$(pids_of "$name")" ]] && break; sleep 0.25; done
        if [[ -n "$(pids_of "$name")" ]]; then
            warn "${LABEL[$name]} non risponde, terminazione forzata"
            kill -9 $(pids_of "$name") 2>/dev/null
        fi
        info "${LABEL[$name]} fermato"
    done
    (( any )) || info "nessun componente attivo"
}

cmd_status() {
    local name pids
    load_env_file
    echo "${BOLD}scada-lite${RESET} — $ROOT"
    for name in "${ORDER[@]}"; do
        pids="$(pids_of "$name")"
        if [[ -n "$pids" ]]; then
            printf "  ${GREEN}●${RESET} %-16s attivo (PID %s)\n" "${LABEL[$name]}" "$(echo $pids)"
        else
            printf "  ${RED}○${RESET} %-16s fermo\n" "${LABEL[$name]}"
        fi
    done
    local kind name hp
    while read -r kind name hp; do
        [[ -z "$name" ]] && continue
        if [[ "$kind" == Omron-UDP || "$hp" == bus:* ]]; then
            echo "  ${kind/-/ }  $name (${hp#bus:}) verificare con «Prova connessione» nell'editor"
        elif [[ "$hp" == serial:* ]]; then
            if [[ -e "${hp#serial:}" ]]; then echo "  ${kind/-/ }  $name (${hp#serial:}) porta presente"; else echo "  ${kind/-/ }  $name (${hp#serial:}) ${RED}porta assente${RESET}"; fi
        elif port_open "${hp%%:*}" "${hp##*:}"; then
            echo "  ${kind/-/ }  $name ($hp) raggiungibile"
        else
            echo "  ${kind/-/ }  $name ($hp) ${RED}non raggiungibile${RESET}"
        fi
    done < <(plc_endpoints)
    if port_open "${DB_HOST:-127.0.0.1}" 3306; then echo "  MariaDB ${DB_HOST:-127.0.0.1}:3306 raggiungibile"; else echo "  MariaDB ${DB_HOST:-127.0.0.1}:3306 ${RED}non raggiungibile${RESET}"; fi
}

cmd_logs() {
    local files=()
    resolve_log_dir
    if [[ $# -gt 0 ]]; then
        [[ -n "${MODULE[$1]:-}" ]] || { fail "componente sconosciuto: $1 (daemon | hmi | sim)"; exit 2; }
        files=("$LOG_DIR/$1.console.log")
    else
        for name in "${ORDER[@]}"; do [[ -f "$LOG_DIR/$name.console.log" ]] && files+=("$LOG_DIR/$name.console.log"); done
    fi
    [[ ${#files[@]} -gt 0 ]] || { fail "nessun log in $LOG_DIR"; exit 1; }
    tail -n 30 -F "${files[@]}"
}

case "${1:-}" in
    start) shift; cmd_start "$@" ;;
    stop) cmd_stop ;;
    restart) shift; cmd_stop; cmd_start "$@" ;;
    status) cmd_status ;;
    logs) shift; cmd_logs "$@" ;;
    remoto) cd "$ROOT" && exec "$PY" -m web_remote gestione -c "$CONFIG" ;;
    licenza) shift; cd "$ROOT" && exec "$PY" -m scada_core.licensing -c "$CONFIG" "${@:-stato}" ;;
    *) sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
