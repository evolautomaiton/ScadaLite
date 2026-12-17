#!/usr/bin/env bash
# Prepara la cartella di installazione per Windows (eseguire su Linux, dalla radice o da qui):
#
#   windows/build.sh [--online] [--no-python] [--no-zip] [--no-update] [--config CARTELLA] [DESTINAZIONE]
#
#   DESTINAZIONE   default: dist/scada-lite-windows (viene ricreata)
#   --online       senza i pacchetti per Windows: installa.bat li scaricherà da Internet
#   --no-python    senza l'installer di Python 3.12 (sul PC deve esserci già)
#   --no-zip       non crea lo .zip accanto alla cartella
#   --config DIR   configurazione da includere (default: config, cioè quella attuale)
#   --no-update    non crea il pacchetto di solo aggiornamento
#
# Oltre al pacchetto completo crea DESTINAZIONE-aggiornamento (e il suo .zip): lo stesso senza
# config\ e senza l'installer di Python, da copiare sopra un'installazione esistente senza
# toccarne progetto, impostazioni e ricette (istruzioni in AGGIORNAMENTO.txt).
# Contenuto: installa.bat, scada.bat, disinstalla.bat, LEGGIMI.txt, MANUALE_UTENTE.pdf, MANUALE_ACCESSO_REMOTO.txt,
# GUIDA_OPERATORE_ACCESSO_REMOTO.pdf, LICENZA.txt, EULA.txt,
# licenze\, tools\, config\ (senza credenziali, utenti remoti e certificati), sql\,
# pacchetti\ (scada-lite + dipendenze per Windows 64 bit, Python 3.12), python\ (installer).

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HERE="$ROOT/windows"
PY="$ROOT/.venv/bin/python"
PYTHON_VERSION="3.12"
PYTHON_INSTALLER="3.12.10"   # ultima 3.12 con installer per Windows
OUT="$ROOT/dist/scada-lite-windows"
CONFIG_SRC="$ROOT/config"
online=0 with_python=1 with_zip=1 with_update=1
# pacchetti facoltativi inclusi nel pacchetto offline: interfacce CAN di python-can che non
# richiedono altro (PCAN, Kvaser, IXXAT, Vector funzionano già con i driver del costruttore),
# pywin32, strumenti per diagnosticare l'installazione e pip/setuptools/wheel aggiornati
OPTIONAL_REQS=(
    "python-can[pywin32,serial]"   # [pcan] no: "uptime" non ha wheel e pip ripiega su python-can 3.x
    "pywin32" "windows-curses" "gs-usb" "cantact" "canalystii" "python-can-candle"
    "pytest" "pytest-asyncio"
    "pip" "setuptools" "wheel"
)

while [[ $# -gt 0 ]]; do
    case "$1" in
        --online) online=1 ;;
        --no-python) with_python=0 ;;
        --no-zip) with_zip=0 ;;
        --no-update) with_update=0 ;;
        --config) CONFIG_SRC="$(cd "$2" && pwd)"; shift ;;
        -h|--help) sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        -*) echo "opzione sconosciuta: $1" >&2; exit 2 ;;
        *) OUT="$(realpath -m "$1")" ;;
    esac
    shift
done

[[ -x "$PY" ]] || { echo "manca .venv: python -m venv .venv && .venv/bin/pip install -e '.[dev]'" >&2; exit 1; }
case "$OUT" in "$ROOT"|"$ROOT-aggiornamento"|"$ROOT/config"*|"$ROOT/src"*|/) echo "destinazione non valida: $OUT" >&2; exit 2 ;; esac

echo "== cartella $OUT"
rm -rf "$OUT"
mkdir -p "$OUT/tools" "$OUT/pacchetti" "$OUT/sql"

# Testi per Windows: fine riga CRLF; .ps1 e .txt con BOM UTF-8 (PowerShell 5.1 altrimenti
# legge gli accenti come ANSI). I .bat restano ASCII.
to_windows() {  # to_windows sorgente destinazione [bom]
    "$PY" - "$1" "$2" "${3:-}" <<'PYEOF'
import sys
src, dst, bom = sys.argv[1], sys.argv[2], sys.argv[3] == "bom"
text = open(src, encoding="utf-8-sig").read().replace("\r\n", "\n").replace("\n", "\r\n")
with open(dst, "w", encoding="utf-8-sig" if bom else "utf-8", newline="") as handle:
    handle.write(text)
PYEOF
}
for f in installa.bat scada.bat disinstalla.bat; do
    LC_ALL=C grep -q '[^[:print:][:space:]]' "$HERE/$f" && { echo "$f deve essere ASCII" >&2; exit 1; }
    to_windows "$HERE/$f" "$OUT/$f"
done
to_windows "$HERE/LEGGIMI.txt" "$OUT/LEGGIMI.txt" bom
to_windows "$ROOT/docs/Manuale_accesso_remoto.md" "$OUT/MANUALE_ACCESSO_REMOTO.txt" bom
to_windows "$ROOT/src/hmi/legal/licenza.txt" "$OUT/LICENZA.txt" bom
echo "== manuale utente (PDF)"
if "$PY" "$ROOT/docs/manuale/genera_manuale.py" --pdf "$OUT/MANUALE_UTENTE.pdf" >/dev/null; then
    echo "   MANUALE_UTENTE.pdf ($(du -h "$OUT/MANUALE_UTENTE.pdf" | cut -f1))"
else   # senza Chrome/Chromium o senza il pacchetto markdown il pacchetto si crea lo stesso
    echo "   manuale NON generato: servono Chrome o Chromium e il pacchetto markdown (pip install markdown)" >&2
fi
echo "== guida per l'operatore dell'accesso remoto (PDF)"
if "$PY" "$ROOT/docs/guida_operatore/genera_guida.py" --pdf "$OUT/GUIDA_OPERATORE_ACCESSO_REMOTO.pdf" >/dev/null; then
    echo "   GUIDA_OPERATORE_ACCESSO_REMOTO.pdf ($(du -h "$OUT/GUIDA_OPERATORE_ACCESSO_REMOTO.pdf" | cut -f1))"
else
    echo "   guida NON generata: servono Chrome o Chromium e il pacchetto markdown (pip install markdown)" >&2
fi
to_windows "$ROOT/src/hmi/legal/eula.txt" "$OUT/EULA.txt" bom
mkdir -p "$OUT/licenze"   # licenze GNU delle librerie di terze parti (Qt/PySide6, asyncua, python-can)
to_windows "$ROOT/src/hmi/legal/lgpl-3.0.txt" "$OUT/licenze/LGPL-3.0.txt"
to_windows "$ROOT/src/hmi/legal/gpl-3.0.txt" "$OUT/licenze/GPL-3.0.txt"
for f in "$HERE"/tools/*.ps1; do to_windows "$f" "$OUT/tools/$(basename "$f")" bom; done
cp "$HERE"/tools/*.py "$OUT/tools/"
cp "$ROOT"/sql/*.sql "$OUT/sql/"

echo "== configurazione da $CONFIG_SRC"
mkdir -p "$OUT/config"
# mai nel pacchetto: credenziali (ambiente.env), utenti remoti (hash delle password e segreti TOTP)
# e certificato dell'accesso remoto con la sua chiave privata (ogni impianto genera il proprio)
(cd "$CONFIG_SRC" && find . -path ./remote_tls -prune -o -type f ! -name '*.bak' ! -name '*.tmp' ! -name '*.local.yaml' \
    ! -name 'ambiente.env' ! -name 'remote_users.yaml' ! -name 'licenza.*' -exec cp --parents {} "$OUT/config/" \;)
to_windows "$HERE/ambiente.env.esempio" "$OUT/config/ambiente.env.esempio"
if [[ -f "$OUT/config/plant.yaml" ]]; then   # accesso remoto spento: si accende sul PC dell'impianto
    PYTHONPATH="$ROOT/src" "$PY" -c 'import sys; from web_remote.control import set_enabled; set_enabled(sys.argv[1], False)' \
        "$OUT/config/plant.yaml"
    # password delle telecamere scritte in chiaro: tolte (restano quelle come ${VARIABILE})
    PYTHONPATH="$ROOT/src" "$PY" - "$OUT/config/plant.yaml" <<'EOF'
import sys
from scada_core.cameras import cameras_path, load_cameras, save_cameras
from scada_core.config import ConfigFile
config = ConfigFile.load(sys.argv[1])
path = cameras_path(config)
inside = path.resolve().is_relative_to(config.base_dir.resolve())
if not inside:
    print("   ATTENZIONE: cameras_file fuori dalla cartella config, password non controllate:", path)
elif path.exists():
    specs = load_cameras(config, raw=True)
    cleared = [s.name for s in specs if s.password and not s.password.strip().startswith("${")]
    for spec in specs:
        if spec.name in cleared:
            spec.password = ""
    if cleared:
        save_cameras(path, specs)
        print("   password delle telecamere tolte dal pacchetto:", ", ".join(cleared))
EOF
fi

echo "== pacchetto scada-lite"
WHEEL_DIR="$(mktemp -d)"
trap 'rm -rf "$WHEEL_DIR"' EXIT
"$PY" -m pip wheel --quiet --no-deps --wheel-dir "$WHEEL_DIR" "$ROOT"
cp "$WHEEL_DIR"/scada_lite-*.whl "$OUT/pacchetti/"
WHEEL="$(ls "$OUT"/pacchetti/scada_lite-*.whl)"

if (( ! online )); then
    echo "== dipendenze per Windows 64 bit, Python $PYTHON_VERSION"
    # stesse versioni dell'ambiente di sviluppo (quelle provate dai test)
    "$PY" -m pip freeze --exclude-editable | grep -v '^#' >"$WHEEL_DIR/constraints.txt"
    "$PY" -m pip download --quiet --disable-pip-version-check \
        --only-binary=:all: --platform win_amd64 --python-version "$PYTHON_VERSION" --implementation cp \
        --constraint "$WHEEL_DIR/constraints.txt" \
        --dest "$OUT/pacchetti" "$WHEEL[hmi]"

    echo "== pacchetti facoltativi (adattatori CAN, pywin32, diagnostica, pip)"
    # uno per volta: se uno non ha il wheel per Windows si salta senza fermare il build.
    # installa.ps1 installa quelli elencati in pacchetti/facoltativi.txt, senza Internet.
    : >"$OUT/pacchetti/facoltativi.txt"
    for req in "${OPTIONAL_REQS[@]}"; do
        if "$PY" -m pip download --quiet --disable-pip-version-check \
            --only-binary=:all: --platform win_amd64 --python-version "$PYTHON_VERSION" --implementation cp \
            --constraint "$WHEEL_DIR/constraints.txt" --dest "$OUT/pacchetti" "$req" >/dev/null 2>&1; then
            echo "$req" >>"$OUT/pacchetti/facoltativi.txt"
            echo "   + $req"
        else
            echo "   - $req (nessun wheel per Windows: saltato)"
        fi
    done

    echo "== dipendenze solo per Windows (marcatori sys_platform == \"win32\" che pip salta su Linux)"
    optional_args=()
    while IFS= read -r req; do optional_args+=(--optional "$req"); done <"$OUT/pacchetti/facoltativi.txt"
    "$PY" "$HERE/dipendenze_windows.py" "$OUT/pacchetti" --python-version "$PYTHON_VERSION" \
        --constraint "$WHEEL_DIR/constraints.txt" --root "scada-lite[hmi]" "${optional_args[@]}" \
        || { echo "pacchetto offline incompleto: l'installazione senza Internet fallirebbe" >&2; exit 1; }
    sed -i 's/$/\r/' "$OUT/pacchetti/facoltativi.txt"
fi

if (( with_python )); then
    echo "== installer Python $PYTHON_INSTALLER"
    mkdir -p "$OUT/python"
    CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/scada-lite"
    INSTALLER="python-$PYTHON_INSTALLER-amd64.exe"
    mkdir -p "$CACHE"
    if [[ ! -s "$CACHE/$INSTALLER" ]]; then
        curl -fsSL -o "$CACHE/$INSTALLER.part" "https://www.python.org/ftp/python/$PYTHON_INSTALLER/$INSTALLER"
        mv "$CACHE/$INSTALLER.part" "$CACHE/$INSTALLER"
    fi
    cp "$CACHE/$INSTALLER" "$OUT/python/"
fi

{
    echo "scada-lite $(git -C "$ROOT" describe --always --dirty 2>/dev/null || echo sconosciuta)"
    echo "preparato il $(date '+%d/%m/%Y %H:%M')"
    echo "Python $PYTHON_VERSION, pacchetti: $( ((online)) && echo 'da Internet' || echo 'inclusi')"
} | sed 's/$/\r/' >"$OUT/VERSIONE.txt"

UPD="$OUT-aggiornamento"
if (( with_update )); then
    echo "== pacchetto di solo aggiornamento (senza config e senza installer di Python)"
    rm -rf "$UPD"
    cp -a "$OUT" "$UPD"
    rm -rf "$UPD/config" "$UPD/python"
    to_windows "$HERE/AGGIORNAMENTO.txt" "$UPD/AGGIORNAMENTO.txt" bom
    sed -i '1s/\r$/ (solo aggiornamento)\r/' "$UPD/VERSIONE.txt"
fi

if (( with_zip )); then
    echo "== archivio"
    dirs=("$OUT")
    (( with_update )) && dirs+=("$UPD")
    for dir in "${dirs[@]}"; do
        rm -f "$dir.zip"
        (cd "$(dirname "$dir")" && "$PY" -m zipfile -c "$(basename "$dir").zip" "$(basename "$dir")")
    done
fi

echo
echo "Pronto: $OUT ($(du -sh "$OUT" | cut -f1))"
(( with_zip )) && echo "        $OUT.zip ($(du -sh "$OUT.zip" | cut -f1))"
echo "  prima installazione: copiare la cartella (o estrarre lo zip) e fare doppio clic su installa.bat"
if (( with_update )); then
    echo "Aggiornamento: $UPD ($(du -sh "$UPD" | cut -f1))"
    (( with_zip )) && echo "        $UPD.zip ($(du -sh "$UPD.zip" | cut -f1))"
    echo "  impianto già installato: fermare SCADA, copiare sopra l'installazione, rilanciare installa.bat"
fi
