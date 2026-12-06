#!/usr/bin/env bash
# Installazione di scada-lite su Linux, dalla cartella del progetto:
#
#   ./installa.sh [opzioni]
#
#   --dev                 anche gli strumenti di sviluppo e test (pytest)
#   --verifica            controlla soltanto cosa manca, senza installare nulla
#   --senza-sistema       non installa pacchetti di sistema (nessun sudo): solo l'ambiente Python
#   --pacchetti DIR       installa senza Internet dai pacchetti in DIR (preparati con --scarica)
#   --scarica DIR         scarica in DIR i pacchetti Python per un'installazione senza Internet ed esce
#                         (stessa architettura e stessa versione di Python del PC di destinazione)
#   --can IF:BITRATE      attiva l'interfaccia SocketCAN all'avvio, es. --can can0:250000 (ripetibile)
#   --avvio-automatico    avvia SCADA all'accesso dell'utente
#   --senza-menu          non crea le voci nel menu delle applicazioni
#   --rimuovi             toglie voci di menu, avvio automatico e servizi CAN (la cartella resta)
#   --accetta-eula        accetta l'EULA senza chiedere (installazioni automatiche): vale come
#                         accettazione da parte di chi lancia il comando
#
# All'inizio viene mostrato il contratto di licenza con l'utente finale (EULA), da accettare per
# proseguire. L'accettazione è registrata in eula-accettata.txt e richiesta di nuovo solo se il
# testo dell'EULA cambia.
#
# Cosa fa: trova (o installa) Python 3.11+, installa le librerie di sistema per l'HMI Qt e gli
# strumenti CAN, crea .venv con tutte le dipendenze (OPC UA, Rockwell, Omron, Modbus, CAN/CANopen,
# MariaDB, HMI), verifica che ogni libreria si importi, abilita l'utente alle porte seriali.
# Si può rilanciare quando si vuole: aggiorna senza rifare ciò che è già a posto.

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
VENV="$ROOT/.venv"
PY="$VENV/bin/python"
MIN_PYTHON="3.11"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
AUTOSTART="${XDG_CONFIG_HOME:-$HOME/.config}/autostart/scada-lite.desktop"
EULA="$ROOT/src/hmi/legal/eula.txt"
EULA_RECORD="$ROOT/eula-accettata.txt"

dev=0 check_only=0 system=1 menu=1 autostart=0 remove=0 accept_eula=0
offline_dir="" download_dir=""
can_specs=()

usage() { sed -n '2,27p' "$0" | sed 's/^# \{0,1\}//'; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dev) dev=1 ;;
        --verifica) check_only=1 ;;
        --senza-sistema) system=0 ;;
        --pacchetti) offline_dir="$(realpath -m "${2:?manca la cartella}")"; shift ;;
        --scarica) download_dir="$(realpath -m "${2:?manca la cartella}")"; shift ;;
        --can) can_specs+=("${2:?manca IF:BITRATE}"); shift ;;
        --avvio-automatico) autostart=1 ;;
        --senza-menu) menu=0 ;;
        --rimuovi) remove=1 ;;
        --accetta-eula) accept_eula=1 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "opzione sconosciuta: $1 (./installa.sh --help)" >&2; exit 2 ;;
    esac
    shift
done

if [[ -t 1 ]]; then
    GREEN=$'\e[32m' RED=$'\e[31m' YELLOW=$'\e[33m' CYAN=$'\e[36m' BOLD=$'\e[1m' RESET=$'\e[0m'
else
    GREEN="" RED="" YELLOW="" CYAN="" BOLD="" RESET=""
fi
step() { echo; echo "${CYAN}== $*${RESET}"; }
ok() { echo "   ${GREEN}✓${RESET} $*"; }
info() { echo "     $*"; }
warn() { echo "   ${YELLOW}▲${RESET} $*"; }
fail() { echo "   ${RED}✗ $*${RESET}" >&2; exit 1; }

problems=0
missing() { echo "   ${RED}✗${RESET} $*"; problems=$((problems + 1)); }

# ---- privilegi e gestore dei pacchetti --------------------------------------------------
SUDO=()
if [[ $EUID -ne 0 ]]; then
    if command -v sudo >/dev/null 2>&1; then SUDO=(sudo); else SUDO=(); fi
fi
can_root() { [[ $EUID -eq 0 || ${#SUDO[@]} -gt 0 ]]; }
as_root() { if [[ $EUID -eq 0 ]]; then "$@"; else "${SUDO[@]}" "$@"; fi; }

PM=""
for candidate in apt-get dnf zypper pacman; do
    if command -v "$candidate" >/dev/null 2>&1; then PM="$candidate"; break; fi
done

# Librerie di sistema per PySide6 (piattaforma xcb, OpenGL, font) e strumenti CAN (candump, ip).
system_packages() {
    case "$PM" in
        apt-get) echo "libxcb-cursor0 libxkbcommon-x11-0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-randr0" \
                      "libxcb-render-util0 libxcb-shape0 libxcb-xinerama0 libxcb-xkb1 libegl1 libgl1 libfontconfig1" \
                      "libdbus-1-3 can-utils iproute2" ;;
        dnf) echo "xcb-util-cursor xcb-util-wm xcb-util-image xcb-util-keysyms xcb-util-renderutil libxkbcommon-x11" \
                  "mesa-libEGL mesa-libGL fontconfig dbus-libs can-utils iproute" ;;
        zypper) echo "libxcb-cursor0 libxkbcommon-x11-0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-render-util0" \
                     "Mesa-libEGL1 Mesa-libGL1 fontconfig can-utils iproute2" ;;
        pacman) echo "xcb-util-cursor xcb-util-wm xcb-util-image xcb-util-keysyms xcb-util-renderutil libxkbcommon-x11" \
                     "libglvnd fontconfig can-utils iproute2" ;;
    esac
}

pkg_installed() {
    case "$PM" in
        apt-get) dpkg-query -W -f='${Status}' "$1" 2>/dev/null | grep -q "install ok installed" ;;
        dnf|zypper) rpm -q "$1" >/dev/null 2>&1 ;;
        pacman) pacman -Q "$1" >/dev/null 2>&1 ;;
        *) return 0 ;;
    esac
}

apt_updated=0
pkg_install() {  # installa i pacchetti; se l'insieme fallisce, uno per uno (nomi diversi tra versioni)
    [[ $# -gt 0 ]] || return 0
    local cmd=()
    case "$PM" in
        apt-get)
            if (( ! apt_updated )); then as_root apt-get update -qq || true; apt_updated=1; fi
            cmd=(env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq) ;;
        dnf) cmd=(dnf install -y -q) ;;
        zypper) cmd=(zypper --non-interactive --quiet install) ;;
        pacman) cmd=(pacman -S --needed --noconfirm) ;;
    esac
    as_root "${cmd[@]}" "$@" && return 0
    local failed=()
    for package in "$@"; do as_root "${cmd[@]}" "$package" >/dev/null 2>&1 || failed+=("$package"); done
    [[ ${#failed[@]} -eq 0 ]] || warn "pacchetti non installati (nomi diversi su questa distribuzione?): ${failed[*]}"
}

# ---- Python -------------------------------------------------------------------------------
python_ok() {  # python_ok eseguibile: versione sufficiente e modulo venv completo (ensurepip)
    "$1" -c "import sys, venv, ensurepip; sys.exit(0 if sys.version_info >= (${MIN_PYTHON/./, }) else 1)" >/dev/null 2>&1
}

python_version() { "$1" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null; }

find_python() {  # preferenza per 3.12, la versione usata anche dal pacchetto per Windows
    local candidate path
    for candidate in python3.12 python3.13 python3.11 python3.14 python3; do
        path="$(command -v "$candidate" 2>/dev/null)" || continue
        if python_ok "$path"; then echo "$path"; return 0; fi
    done
    return 1
}

newest_python_without_venv() {  # Python >= 3.11 presente ma senza il pacchetto venv (Debian/Ubuntu)
    local candidate path
    for candidate in python3.12 python3.13 python3.11 python3.14 python3; do
        path="$(command -v "$candidate" 2>/dev/null)" || continue
        "$path" -c "import sys; sys.exit(0 if sys.version_info >= (${MIN_PYTHON/./, }) else 1)" 2>/dev/null && { echo "$path"; return 0; }
    done
    return 1
}

install_python() {
    local base version
    case "$PM" in
        apt-get)
            if base="$(newest_python_without_venv)"; then
                version="$(python_version "$base")"
                pkg_install "python$version-venv"
            else
                pkg_install python3.12 python3.12-venv || pkg_install python3.11 python3.11-venv
            fi ;;
        dnf) pkg_install python3 || pkg_install python3.12 ;;
        zypper) pkg_install python312 || pkg_install python311 ;;
        pacman) pkg_install python ;;
        *) return 1 ;;
    esac
}

# ---- rimozione ----------------------------------------------------------------------------
remove_integration() {
    step "Rimozione delle integrazioni"
    rm -f "$APPS_DIR"/scada-lite-*.desktop "$AUTOSTART"
    ok "voci di menu e avvio automatico rimossi"
    local unit
    for unit in /etc/systemd/system/scada-can-*.service; do
        [[ -e "$unit" ]] || continue
        as_root systemctl disable --now "$(basename "$unit")" >/dev/null 2>&1 || true
        as_root rm -f "$unit" && ok "rimosso $(basename "$unit")"
    done
    command -v systemctl >/dev/null 2>&1 && can_root && as_root systemctl daemon-reload >/dev/null 2>&1 || true
    info "la cartella $ROOT e .venv restano: per eliminare tutto, ./scada.sh stop e poi cancellare la cartella"
}

# ---- voci di menu e avvio automatico ----------------------------------------------------
desktop_entry() {  # desktop_entry file nome commento argomenti terminale
    local quoted="\"$ROOT/scada.sh\""
    cat >"$1" <<EOF
[Desktop Entry]
Type=Application
Name=$2
Comment=$3
Exec=$quoted $4
Path=$ROOT
Icon=utilities-system-monitor
Terminal=$5
Categories=Utility;
EOF
}

install_menu() {
    mkdir -p "$APPS_DIR"
    rm -f "$APPS_DIR"/scada-lite-*.desktop
    desktop_entry "$APPS_DIR/scada-lite-avvia.desktop" "SCADA - Avvia" "Avvia daemon, logger e HMI" "start" false
    desktop_entry "$APPS_DIR/scada-lite-modifica.desktop" "SCADA - Modifica pagine" "Avvia SCADA con l'HMI in modalità modifica" "start --edit" false
    desktop_entry "$APPS_DIR/scada-lite-demo.desktop" "SCADA - Demo (PLC simulato)" "PLC simulato, nessun database" "start --demo" false
    desktop_entry "$APPS_DIR/scada-lite-arresta.desktop" "SCADA - Arresta" "Ferma HMI, daemon e simulatore" "stop" false
    desktop_entry "$APPS_DIR/scada-lite-log.desktop" "SCADA - Log" "Log in tempo reale" "logs" true
    command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APPS_DIR" >/dev/null 2>&1
    ok "menu delle applicazioni: SCADA - Avvia, Modifica pagine, Demo, Arresta, Log"
}

install_autostart() {
    mkdir -p "$(dirname "$AUTOSTART")"
    desktop_entry "$AUTOSTART" "SCADA" "Avvia scada-lite all'accesso" "start" false
    echo "X-GNOME-Autostart-Delay=10" >>"$AUTOSTART"
    ok "avvio automatico all'accesso di $USER ($AUTOSTART)"
}

# ---- SocketCAN ------------------------------------------------------------------------------
install_can() {  # install_can can0:250000
    local iface="${1%%:*}" bitrate="${1#*:}" ip unit
    [[ "$iface" =~ ^[A-Za-z0-9_-]{1,15}$ && "$bitrate" =~ ^[0-9]+$ && "$1" == *:* ]] \
        || { warn "--can $1 non valido (atteso interfaccia:bitrate, es. can0:250000)"; return; }
    if ! command -v systemctl >/dev/null 2>&1 || ! can_root; then
        warn "$iface: serve systemd e sudo; a mano: sudo ip link set $iface up type can bitrate $bitrate"
        return
    fi
    ip="$(command -v ip || echo /sbin/ip)"
    unit="/etc/systemd/system/scada-can-$iface.service"
    as_root tee "$unit" >/dev/null <<EOF
[Unit]
Description=Interfaccia SocketCAN $iface a $bitrate bit/s (scada-lite)
BindsTo=sys-subsystem-net-devices-$iface.device
After=sys-subsystem-net-devices-$iface.device

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStartPre=-$ip link set $iface down
ExecStart=$ip link set $iface up type can bitrate $bitrate restart-ms 100
ExecStop=$ip link set $iface down

[Install]
WantedBy=sys-subsystem-net-devices-$iface.device
EOF
    as_root systemctl daemon-reload
    as_root systemctl enable "scada-can-$iface.service" >/dev/null 2>&1
    if [[ -e "/sys/class/net/$iface" ]]; then
        as_root systemctl restart "scada-can-$iface.service" && ok "$iface attiva a $bitrate bit/s (si riattiva da sola all'avvio e quando si collega l'adattatore)"
    else
        ok "$iface configurata a $bitrate bit/s: si attiverà quando l'adattatore sarà collegato"
    fi
}

# ---- verifica delle librerie Python ---------------------------------------------------------
check_libraries() {  # stampa lo stato di ogni libreria; codice di uscita = numero di mancanti
    PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}" "$PY" -m scada_core.verifica_installazione "$@"
}

check_qt_display() {  # prova reale della piattaforma grafica (rivela le librerie di sistema mancanti)
    [[ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]] || { info "nessuna sessione grafica: prova dell'HMI saltata"; return 0; }
    local output
    if output="$(timeout 20 "$PY" -c 'from PySide6.QtWidgets import QApplication; app = QApplication([]); print(app.platformName())' 2>&1)"; then
        ok "HMI: piattaforma grafica $(tail -n1 <<<"$output")"
    else
        missing "l'HMI non riesce ad aprire la finestra: $(grep -m1 -iE 'could not|error|cannot' <<<"$output" || tail -n1 <<<"$output")"
        info "di solito manca una libreria xcb: rilanciare ./installa.sh senza --senza-sistema"
    fi
}

serial_group() {
    local group
    for group in dialout uucp; do getent group "$group" >/dev/null 2>&1 && { echo "$group"; return 0; }; done
    return 1
}

# ---- EULA ----------------------------------------------------------------------------------
eula_hash() { sha256sum "$EULA" | cut -d' ' -f1; }

eula_accepted() {  # già accettata questa versione esatta del testo?
    [[ -f "$EULA" && -f "$EULA_RECORD" ]] && grep -q "SHA-256: $(eula_hash)" "$EULA_RECORD"
}

accept_eula_or_exit() {
    step "Contratto di licenza con l'utente finale (EULA)"
    [[ -f "$EULA" ]] || fail "testo dell'EULA non trovato ($EULA): copia del programma incompleta"
    if eula_accepted; then
        ok "già accettato ($(sed -n '2p' "$EULA"))"
        return
    fi
    local how answer
    if (( accept_eula )); then
        how="opzione --accetta-eula"
        ok "accettato con --accetta-eula"
    else
        [[ -t 0 && -t 1 ]] || fail "l'EULA va accettato: lanciare da un terminale, oppure con --accetta-eula"
        echo "     Si apre il testo dell'EULA (frecce o spazio per scorrere, q per chiudere)."
        echo "     La Licenza d'uso commerciale completa è in src/hmi/legal/licenza.txt."
        read -r -p "     Invio per leggere... " _
        if command -v less >/dev/null 2>&1; then less "$EULA"; else more "$EULA"; fi
        read -r -p "   Accetti l'EULA e la Licenza d'uso commerciale? Scrivi «si» per accettare: " answer
        case "${answer,,}" in
            si|sì|s|yes|y) how="risposta «$answer» nel terminale" ;;
            *) echo "   ${RED}✗ EULA non accettato: installazione annullata, nulla è stato modificato.${RESET}" >&2; exit 3 ;;
        esac
        ok "EULA accettato"
    fi
    {
        echo "Accettazione dell'EULA di scada-lite"
        echo "Testo: $(sed -n '2p' "$EULA")"
        echo "SHA-256: $(eula_hash)"
        echo "Accettato da: ${USER:-$(id -un)} su $(hostname)"
        echo "Data: $(date -Iseconds)"
        echo "Modo: $how"
    } >"$EULA_RECORD"
    info "registrato in $(basename "$EULA_RECORD")"
}

# =============================================================================================
echo "${BOLD}scada-lite - installazione in $ROOT${RESET}"

if (( remove )); then remove_integration; exit 0; fi

if [[ -n "$download_dir" ]]; then
    step "Pacchetti per l'installazione senza Internet"
    base="$PY"; [[ -x "$base" ]] || base="$(find_python)" || fail "serve Python $MIN_PYTHON o più recente"
    mkdir -p "$download_dir"
    "$base" -m pip download --disable-pip-version-check -q -d "$download_dir" "$ROOT[hmi]" pip "setuptools>=77" wheel \
        || fail "scaricamento non riuscito"
    find "$download_dir" -maxdepth 1 -name 'scada_lite-*' -delete   # scada-lite si installa dai sorgenti
    ok "$(ls "$download_dir" | wc -l) pacchetti in $download_dir per Python $(python_version "$base") $(uname -m)"
    info "sul PC di destinazione: ./installa.sh --pacchetti $download_dir"
    exit 0
fi

# ---- 0. EULA ----
if (( check_only )); then
    step "EULA"
    if eula_accepted; then
        ok "accettato da $(sed -n 's/^Accettato da: //p' "$EULA_RECORD") il $(sed -n 's/^Data: //p' "$EULA_RECORD")"
    else
        missing "EULA non ancora accettato (si accetta lanciando ./installa.sh)"
    fi
else
    accept_eula_or_exit
fi

# ---- 1. pacchetti di sistema ----
step "Librerie di sistema (HMI Qt, strumenti CAN)"
if [[ -z "$PM" ]]; then
    warn "gestore dei pacchetti non riconosciuto: installare a mano le librerie xcb di Qt se l'HMI non si apre"
else
    read -r -a wanted <<<"$(system_packages)"
    absent=()
    for package in "${wanted[@]}"; do pkg_installed "$package" || absent+=("$package"); done
    if [[ ${#absent[@]} -eq 0 ]]; then
        ok "tutte presenti ($PM)"
    elif (( check_only )); then
        missing "da installare: ${absent[*]}"
    elif (( ! system )); then
        warn "non installate (--senza-sistema): ${absent[*]}"
    elif ! can_root; then
        warn "serve sudo per installare: ${absent[*]}"
    else
        info "installazione: ${absent[*]}"
        pkg_install "${absent[@]}"
        ok "librerie di sistema installate"
    fi
fi

# ---- 2. Python ----
step "Python $MIN_PYTHON o più recente"
if [[ -x "$PY" ]] && python_ok "$PY"; then
    ok "ambiente esistente: Python $(python_version "$PY") in .venv"
    base=""
else
    base="$(find_python)" || base=""
    if [[ -z "$base" ]]; then
        if (( check_only )); then
            missing "Python $MIN_PYTHON+ con il modulo venv non trovato"
        elif (( system )) && can_root && [[ -n "$PM" ]]; then
            info "installazione di Python con $PM..."
            install_python
            base="$(find_python)" || fail "Python $MIN_PYTHON+ ancora non disponibile: installarlo a mano e rilanciare"
        else
            fail "serve Python $MIN_PYTHON+ con il modulo venv (es. sudo apt install python3-venv)"
        fi
    fi
    [[ -n "$base" ]] && ok "$base (Python $(python_version "$base"))"
fi

if (( check_only )); then
    step "Librerie Python"
    if [[ -x "$PY" ]]; then
        check_libraries $( (( dev )) && echo --dev ) || problems=$((problems + $?))
        check_qt_display
    else
        missing "ambiente .venv assente"
    fi
    step "Porte seriali"
    if group="$(serial_group)"; then
        id -nG "$USER" | grep -qw "$group" && ok "$USER è nel gruppo $group" || missing "$USER non è nel gruppo $group (porte seriali non accessibili)"
    fi
    echo
    if (( problems )); then echo "${YELLOW}Da sistemare: $problems. Lanciare ./installa.sh per installare.${RESET}"; exit 1; fi
    echo "${GREEN}Tutto a posto.${RESET}"; exit 0
fi

# ---- 3. ambiente virtuale ----
step "Ambiente Python (.venv)"
if [[ -n "$base" ]]; then
    [[ -d "$VENV" ]] && { info "ambiente non valido o Python troppo vecchio: ricreo .venv"; rm -rf "$VENV"; }
    "$base" -m venv "$VENV" || fail "creazione di .venv non riuscita"
fi
ok "$VENV"

# ---- 4. librerie Python ----
step "Librerie Python (driver, database, HMI)"
extras="hmi"; (( dev )) && extras="dev"
pip_args=(--disable-pip-version-check)
if [[ -n "$offline_dir" ]]; then
    [[ -d "$offline_dir" ]] || fail "cartella dei pacchetti non trovata: $offline_dir"
    pip_args+=(--no-index --find-links "$offline_dir")
    info "dalla cartella $offline_dir (senza Internet)..."
else
    info "scaricamento da Internet (la prima volta qualche minuto: PySide6 è grande)..."
fi
"$PY" -m pip install -q "${pip_args[@]}" --upgrade pip setuptools wheel || warn "aggiornamento di pip non riuscito: continuo"
"$PY" -m pip install -q "${pip_args[@]}" --upgrade -e "$ROOT[$extras]" || fail "installazione delle librerie non riuscita (vedi errori sopra)"
ok "installate (scada-lite[$extras] in modalità modificabile: il codice in src/ si usa direttamente)"

step "Verifica delle librerie"
check_libraries $( (( dev )) && echo --dev ) || fail "alcune librerie non si importano (vedi sopra)"
check_qt_display

# ---- 5. porte seriali ----
step "Porte seriali (Modbus RTU, adattatori USB)"
if group="$(serial_group)"; then
    if id -nG "$USER" | grep -qw "$group"; then
        ok "$USER è già nel gruppo $group"
    elif can_root && as_root usermod -aG "$group" "$USER"; then
        ok "$USER aggiunto al gruppo $group: vale dal prossimo accesso (uscire e rientrare)"
    else
        warn "aggiungere a mano l'utente al gruppo: sudo usermod -aG $group $USER"
    fi
else
    info "nessun gruppo dialout/uucp su questo sistema"
fi

# ---- 6. CAN ----
if [[ ${#can_specs[@]} -gt 0 ]]; then
    step "Interfacce SocketCAN"
    for spec in "${can_specs[@]}"; do install_can "$spec"; done
fi

# ---- 7. cartelle, menu, avvio automatico ----
step "Cartelle e collegamenti"
mkdir -p "$ROOT/logs" "$ROOT/run"
chmod +x "$ROOT/scada.sh"
ok "cartelle logs/ e run/"
(( menu )) && install_menu
(( autostart )) && install_autostart
if [[ ! -f "$ROOT/config/ambiente.env" ]]; then
    info "facoltativo: indirizzi dei PLC e password in config/ambiente.env (modello: windows/ambiente.env.esempio)"
fi

echo
echo "${GREEN}${BOLD}Installazione completata.${RESET}"
echo "  - prova senza PLC:   ./scada.sh start --demo"
echo "  - impianto reale:    configurare config/connections.yaml (o dall'HMI: Tag e connessioni), poi ./scada.sh start"
echo "  - controllo:         ./installa.sh --verifica"
(( dev )) && echo "  - test:              .venv/bin/python -m pytest"
exit 0
