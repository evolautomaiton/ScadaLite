"""Licenze offline: codice richiesta legato alla macchina, licenza firmata Ed25519.

Flusso: lo SCADA mostra il *codice richiesta* (impronta del PC); il generatore licenze, che
custodisce la chiave privata, emette una licenza firmata per quel codice; lo SCADA verifica la
firma con la chiave pubblica qui sotto e applica edizione, limiti e opzioni. Nessuna connessione
a Internet: senza la chiave privata non si possono creare licenze valide.

Senza licenza valida lo SCADA funziona in **demo**: tutto abilitato, nessun limite di tempo,
ma i driver PLC sono sostituiti dalla simulazione.

Formato della licenza (testo, si può incollare anche spezzato su più righe):
    SLL1.<payload JSON in base64url>.<firma Ed25519 in base64url>
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import platform
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from loguru import logger

from .config import ConfigFile, load_structured_file
from .errors import ConfigError

# Chiave pubblica del generatore licenze (Ed25519, 32 byte in base64). La privata NON è qui.
PUBLIC_KEY = "r5OkHms1F/ilJVR9pYXrUsZ2zx/0iwD3vNl/6h940BE="

LICENSE_FILE = "licenza.lic"
STATE_FILE = "licenza.stato"
TOKEN_PREFIX = "SLL1"
REQUEST_PREFIX = "SL1"
EDITIONS = ("demo", "sviluppo", "runtime")
OPTIONS = ("plc", "remoto", "storico", "ricette")
EDITION_LABELS = {"demo": "Demo", "sviluppo": "Sviluppo", "runtime": "Runtime"}
OPTION_LABELS = {"plc": "Comunicazione PLC", "remoto": "Accesso remoto", "storico": "Storico", "ricette": "Ricette"}
CUSTOMER_FIELDS = ("codice", "ragione_sociale", "indirizzo", "email", "telefono")
CUSTOMER_LABELS = {"codice": "Codice cliente", "ragione_sociale": "Ragione sociale", "indirizzo": "Indirizzo",
                   "email": "E-mail", "telefono": "Telefono"}
TICK_S = 60                 # ogni quanto i processi aggiornano il contatore delle ore
_MAX_STEP_S = 2 * TICK_S    # oltre questo intervallo il PC era spento: non si conta


class LicenseError(ValueError):
    """Licenza illeggibile, non firmata da noi o non valida per questo PC."""


# ---- impronta della macchina ---------------------------------------------------------------------
def _read(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


def _windows_components() -> list[str]:
    import ctypes
    import winreg  # type: ignore[import-not-found]

    guid = ""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            guid = str(winreg.QueryValueEx(key, "MachineGuid")[0])
    except OSError:
        pass
    volume = ""
    try:
        serial = ctypes.c_uint32()
        root = os.environ.get("SystemDrive", "C:") + "\\"
        if ctypes.windll.kernel32.GetVolumeInformationW(  # type: ignore[attr-defined]
                ctypes.c_wchar_p(root), None, 0, ctypes.byref(serial), None, None, None, 0):
            volume = f"{serial.value:08X}"
    except (OSError, AttributeError):
        pass
    return [guid, volume, os.environ.get("COMPUTERNAME", "") or platform.node()]


def _posix_components() -> list[str]:
    machine_id = _read("/etc/machine-id") or _read("/var/lib/dbus/machine-id")
    board = "|".join(_read(f"/sys/class/dmi/id/{name}") for name in ("sys_vendor", "product_name", "board_vendor", "board_name"))
    return [machine_id, board.strip("|"), platform.node()]


def machine_components() -> list[str]:
    """Tre identificativi del PC: id del sistema operativo, disco/scheda madre, nome del computer.
    Basta che due su tre coincidano: si può cambiare un componente senza riattivare."""
    try:
        parts = _windows_components() if sys.platform == "win32" else _posix_components()
    except Exception as exc:  # impronta sempre calcolabile, al limite parziale
        logger.warning("Impronta della macchina incompleta: {}", exc)
        parts = ["", "", platform.node()]
    return [p.strip().lower() for p in parts]


def _component_hash(index: int, value: str) -> bytes:
    if not value:
        return b"\0\0\0\0"   # componente non disponibile: non conta nel confronto
    return hashlib.sha256(f"scada-lite/{index}/{value}".encode()).digest()[:4]


def _checksum(body: bytes) -> bytes:
    return hashlib.sha256(b"scada-lite/codice/" + body).digest()[:3]


def request_code(components: list[str] | None = None) -> str:
    """Codice richiesta da mandare al fornitore, es. SL1-ABCD-EFGH-IJKL-MNOP-QRST-UVWX."""
    parts = machine_components() if components is None else components
    body = b"".join(_component_hash(i, v) for i, v in enumerate(parts[:3]))
    text = base64.b32encode(body + _checksum(body)).decode()
    return "-".join([REQUEST_PREFIX] + [text[i:i + 4] for i in range(0, len(text), 4)])


def decode_request_code(code: str) -> list[bytes]:
    """Le tre impronte contenute nel codice; LicenseError se il codice è scritto male."""
    text = re.sub(r"[\s\-]", "", code).upper()
    if text.startswith(REQUEST_PREFIX):
        text = text[len(REQUEST_PREFIX):]
    text = text.replace("0", "O").replace("1", "I").replace("8", "B")   # errori di battitura comuni
    if len(text) != 24:
        raise LicenseError("codice richiesta non valido: devono essere 24 caratteri dopo SL1")
    try:
        raw = base64.b32decode(text)
    except ValueError:
        raise LicenseError("codice richiesta non valido: caratteri non ammessi") from None
    body, check = raw[:12], raw[12:]
    if _checksum(body) != check:
        raise LicenseError("codice richiesta non valido: controllo non superato (errore di battitura?)")
    return [body[i:i + 4] for i in range(0, 12, 4)]


def machine_matches(code: str, components: list[str] | None = None) -> bool:
    """Vero se il codice della licenza è di questo PC: almeno 2 impronte su 3 coincidono
    (o tutte quelle confrontabili, se meno di 2 sono disponibili)."""
    licensed = decode_request_code(code)
    current = decode_request_code(request_code(components))
    empty = b"\0\0\0\0"
    comparable = [(a, b) for a, b in zip(licensed, current) if a != empty and b != empty]
    matches = sum(1 for a, b in comparable if a == b)
    return matches >= min(2, len(comparable)) and matches > 0


# ---- licenza -----------------------------------------------------------------------------------
def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@dataclass(frozen=True)
class License:
    edition: str = "demo"
    serial: str = ""
    customer: dict[str, str] = field(default_factory=dict)
    machine: str = ""
    max_tags: int | None = None
    max_pages: int | None = None
    options: dict[str, bool] = field(default_factory=lambda: {"plc": False, "remoto": True, "storico": True, "ricette": True})
    max_hours: float | None = None
    expires: date | None = None
    issued: date | None = None
    raw: dict[str, Any] = field(default_factory=dict, compare=False)

    @property
    def is_demo(self) -> bool:
        return self.edition == "demo"

    @property
    def editor(self) -> bool:
        """Editor di pagine, tag, macro e ricette: non nella Runtime."""
        return self.edition != "runtime"

    def allows(self, option: str) -> bool:
        return bool(self.options.get(option, False))

    @property
    def label(self) -> str:
        text = EDITION_LABELS.get(self.edition, self.edition)
        limits = [f"{self.max_tags} tag" if self.max_tags else "", f"{self.max_pages} pagine" if self.max_pages else ""]
        limits = [x for x in limits if x]
        return f"{text} ({', '.join(limits)})" if limits else (text if self.is_demo else f"{text} illimitata")

    @classmethod
    def from_payload(cls, data: dict[str, Any]) -> "License":
        if data.get("v") != 1:
            raise LicenseError("versione della licenza non supportata: aggiornare scada-lite")
        edition = data.get("edizione")
        if edition not in ("sviluppo", "runtime"):
            raise LicenseError(f"edizione {edition!r} sconosciuta")
        limits = data.get("limiti") or {}
        options = {name: bool((data.get("opzioni") or {}).get(name, False)) for name in OPTIONS}

        def day(key: str) -> date | None:
            value = data.get(key)
            return date.fromisoformat(value) if value else None

        def count(value: Any) -> int | None:
            return int(value) if value else None

        customer = {k: str(v) for k, v in (data.get("cliente") or {}).items() if k in CUSTOMER_FIELDS}
        return cls(edition=edition, serial=str(data.get("seriale", "")), customer=customer,
                   machine=str(data.get("macchina", "")), max_tags=count(limits.get("tag")),
                   max_pages=count(limits.get("pagine")), options=options,
                   max_hours=float(data["ore_max"]) if data.get("ore_max") else None,
                   expires=day("scadenza"), issued=day("emessa"), raw=data)


DEMO = License()
# nessuna restrizione: per chi usa i componenti come libreria (test, strumenti) senza licenza
UNRESTRICTED = License(edition="sviluppo", serial="-", options={name: True for name in OPTIONS})


def build_payload(*, serial: str, customer: dict[str, str], machine: str, edition: str,
                  max_tags: int | None = None, max_pages: int | None = None,
                  options: dict[str, bool] | None = None, max_hours: float | None = None,
                  expires: date | None = None, issued: date | None = None) -> dict[str, Any]:
    """Contenuto di una licenza (usato dal generatore e dai test)."""
    if edition not in ("sviluppo", "runtime"):
        raise LicenseError("edizione: sviluppo o runtime")
    decode_request_code(machine)
    opts = {name: True for name in OPTIONS} | (options or {})
    return {
        "v": 1,
        "seriale": serial,
        "cliente": {k: customer.get(k, "") for k in CUSTOMER_FIELDS},
        "macchina": request_code_normalized(machine),
        "edizione": edition,
        "limiti": {"tag": max_tags or None, "pagine": max_pages or None},
        "opzioni": {name: bool(opts[name]) for name in OPTIONS},
        "ore_max": max_hours or None,
        "scadenza": expires.isoformat() if expires else None,
        "emessa": (issued or date.today()).isoformat(),
    }


def request_code_normalized(code: str) -> str:
    raw = b"".join(decode_request_code(code))
    text = base64.b32encode(raw + _checksum(raw)).decode()
    return "-".join([REQUEST_PREFIX] + [text[i:i + 4] for i in range(0, len(text), 4)])


def sign_license(payload: dict[str, Any], private_key: Any) -> str:
    """Testo della licenza firmato con la chiave privata (Ed25519PrivateKey) del generatore."""
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    return f"{TOKEN_PREFIX}.{_b64(body)}.{_b64(private_key.sign(body))}"


def format_license_file(token: str, payload: dict[str, Any]) -> str:
    customer = payload.get("cliente") or {}
    lines = [
        "Licenza scada-lite - non modificare: il file è firmato.",
        f"Seriale:  {payload.get('seriale', '')}",
        f"Cliente:  {customer.get('ragione_sociale', '')}",
        f"Edizione: {payload.get('edizione', '')}",
        "",
        "-----INIZIO LICENZA-----",
        *[token[i:i + 64] for i in range(0, len(token), 64)],
        "-----FINE LICENZA-----",
        "",
    ]
    return "\r\n".join(lines)


def _public_key(key: str | None = None) -> Any:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    return Ed25519PublicKey.from_public_bytes(base64.b64decode(key or PUBLIC_KEY))


def find_token(text: str) -> str:
    """La licenza dentro un testo (file .lic o incollato, anche spezzato su più righe)."""
    text = re.sub(r"-----[A-Z ]+-----", " ", text)   # i '-' delle righe di inizio/fine sono anche base64url
    match = re.search(rf"{TOKEN_PREFIX}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", re.sub(r"\s+", "", text))
    return match.group(0) if match else ""


def parse_license(text: str, *, public_key: str | None = None, components: list[str] | None = None,
                  check_machine: bool = True) -> License:
    """Verifica firma e macchina; LicenseError con il motivo se non va bene."""
    from cryptography.exceptions import InvalidSignature

    token = find_token(text)
    if not token:
        raise LicenseError("nessuna licenza riconosciuta nel testo")
    _prefix, body_text, signature_text = token.split(".")
    try:
        body, signature = _unb64(body_text), _unb64(signature_text)
    except ValueError:
        raise LicenseError("licenza danneggiata") from None
    try:
        _public_key(public_key or PUBLIC_KEY).verify(signature, body)
    except InvalidSignature:
        raise LicenseError("firma non valida: licenza modificata o non emessa per scada-lite") from None
    try:
        data = json.loads(body)
        lic = License.from_payload(data)
    except (ValueError, TypeError, KeyError) as exc:
        raise LicenseError(f"contenuto della licenza non valido: {exc}") from None
    if check_machine and not machine_matches(lic.machine, components):
        raise LicenseError("la licenza è di un altro PC (codice richiesta diverso)")
    return lic


# ---- stato d'uso (ore e orologio) -----------------------------------------------------------------
class UsageState:
    """Ore di funzionamento e ultimo istante visto, per licenze a tempo.

    L'ora effettiva è il massimo tra l'orologio e l'ultimo istante registrato: spostare indietro
    la data del PC non allunga la licenza. Il file è sigillato con un HMAC legato a PC e seriale;
    se è stato alterato le ore si considerano esaurite."""

    def __init__(self, path: Path, lic: License) -> None:
        self.path = path
        self.license = lic
        self.last_seen = 0.0
        self.seconds = 0.0
        self.tampered = False
        self._load()

    def _key(self) -> bytes:
        return hashlib.sha256(f"scada-lite/stato/{self.license.machine}/{self.license.serial}".encode()).digest()

    def _seal(self, serial: str, last: float, seconds: float) -> str:
        return hmac.new(self._key(), f"{serial}|{last:.0f}|{seconds:.0f}".encode(), "sha256").hexdigest()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict) or data.get("seriale") != self.license.serial:
            return   # stato di un'altra licenza: si riparte
        try:
            last, seconds = float(data["ultimo"]), float(data["secondi"])
        except (KeyError, TypeError, ValueError):
            self.tampered = True
            return
        if not hmac.compare_digest(str(data.get("sigillo", "")), self._seal(self.license.serial, last, seconds)):
            self.tampered = True
            return
        self.last_seen, self.seconds = last, seconds

    def now(self, clock: float | None = None) -> float:
        return max(time.time() if clock is None else clock, self.last_seen)

    @property
    def hours(self) -> float:
        return self.seconds / 3600

    def tick(self, clock: float | None = None) -> None:
        """Aggiunge il tempo dall'ultimo aggiornamento (se breve: con più processi aperti non si
        conta due volte, perché ognuno rilegge l'ultimo istante prima di aggiungere)."""
        self._load()
        now = time.time() if clock is None else clock
        if self.last_seen and 0 < now - self.last_seen <= _MAX_STEP_S:
            self.seconds += now - self.last_seen
        self.last_seen = max(now, self.last_seen)
        self.save()

    def save(self) -> None:
        if self.tampered:
            return
        data = {"seriale": self.license.serial, "ultimo": round(self.last_seen), "secondi": round(self.seconds)}
        data["sigillo"] = self._seal(self.license.serial, data["ultimo"], data["secondi"])
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            logger.warning("Stato della licenza non salvato in {}: {}", self.path, exc)


# ---- verifica complessiva --------------------------------------------------------------------------
def license_path(config: ConfigFile) -> Path:
    return config.base_dir / LICENSE_FILE


def state_path(config: ConfigFile) -> Path:
    return config.base_dir / STATE_FILE


def project_page_count(config: ConfigFile) -> int | None:
    """Pagine (e pop-up) del progetto HMI configurato, senza importare Qt."""
    path = config.resolve(config.section("hmi").get("project"))
    if path is None or not path.exists():
        return None
    try:
        data = load_structured_file(path)
    except ConfigError:
        return None
    pages = data.get("pages") if isinstance(data, dict) else None
    return len(pages) if isinstance(pages, list) else None


@dataclass
class LicenseStatus:
    """Licenza in vigore su questo PC e cosa permette."""

    license: License = DEMO
    problem: str = ""                 # perché una licenza presente non è valida (si è in demo)
    limit_problems: list[str] = field(default_factory=list)  # limiti superati: PLC disattivati
    hours_used: float | None = None
    usage: UsageState | None = None

    @property
    def plc_allowed(self) -> bool:
        return self.license.allows("plc") and not self.limit_problems

    def allows(self, option: str) -> bool:
        return self.license.allows(option)

    @property
    def editor(self) -> bool:
        return self.license.editor

    def check_limits(self, *, tags: int | None = None, pages: int | None = None) -> list[str]:
        lic, problems = self.license, []
        if lic.max_tags and tags is not None and tags > lic.max_tags:
            problems.append(f"{tags} tag, la licenza ne consente {lic.max_tags}")
        if lic.max_pages and pages is not None and pages > lic.max_pages:
            problems.append(f"{pages} pagine, la licenza ne consente {lic.max_pages}")
        self.limit_problems = problems
        return problems

    def summary(self) -> str:
        """Una riga per barra di stato e log."""
        lic = self.license
        if lic.is_demo:
            text = "DEMO - comunicazione PLC disattivata (dati simulati)"
            return f"{text}: {self.problem}" if self.problem else text
        text = f"Licenza {lic.label} - {lic.serial}"
        if self.limit_problems:
            text += " - LIMITI SUPERATI, PLC disattivati: " + "; ".join(self.limit_problems)
        elif not lic.allows("plc"):
            text += " - senza comunicazione PLC"
        return text

    def expired(self, clock: float | None = None) -> str:
        """Motivo per cui la licenza a tempo è scaduta, o stringa vuota."""
        lic = self.license
        if self.usage is None:
            return ""
        if self.usage.tampered:
            return "stato della licenza alterato"
        now = self.usage.now(clock)
        if lic.expires and datetime.fromtimestamp(now).date() > lic.expires:
            return f"licenza scaduta il {lic.expires:%d/%m/%Y}"
        if lic.max_hours and self.usage.hours >= lic.max_hours:
            return f"esaurite le {lic.max_hours:g} ore di utilizzo"
        return ""

    def tick(self, clock: float | None = None) -> bool:
        """Aggiorna il contatore; True se la licenza è appena scaduta (si torna in demo)."""
        if self.usage is None or self.license.is_demo:
            return False
        self.usage.tick(clock)
        self.hours_used = self.usage.hours
        reason = self.expired(clock)
        if reason:
            logger.warning("Licenza {}: {}. Si passa alla modalità demo.", self.license.serial, reason)
            self.license, self.problem, self.usage = DEMO, reason, None
            return True
        return False


def load_status(config: ConfigFile | None, *, public_key: str | None = None,
                components: list[str] | None = None, clock: float | None = None) -> LicenseStatus:
    """Licenza di questo impianto (config/licenza.lic), o demo se manca o non è valida."""
    if config is None:
        return LicenseStatus()
    path = license_path(config)
    if not path.exists():
        return LicenseStatus()
    try:
        lic = parse_license(path.read_text(encoding="utf-8", errors="ignore"), public_key=public_key, components=components)
    except (LicenseError, OSError) as exc:
        logger.warning("Licenza {} non valida, modalità demo: {}", path, exc)
        return LicenseStatus(problem=str(exc))
    status = LicenseStatus(license=lic)
    if lic.expires or lic.max_hours:
        status.usage = UsageState(state_path(config), lic)
        status.hours_used = status.usage.hours
        reason = status.expired(clock)
        if reason:
            logger.warning("Licenza {}: {}. Modalità demo.", lic.serial, reason)
            return LicenseStatus(problem=reason)
    return status


def evaluate(config: ConfigFile | None, *, tags: int | None = None, pages: int | None = None,
             **kwargs: Any) -> LicenseStatus:
    """Licenza + controllo dei limiti; le pagine, se non date, si contano dal progetto configurato."""
    status = load_status(config, **kwargs)
    if pages is None and config is not None and status.license.max_pages:
        pages = project_page_count(config)
    if status.check_limits(tags=tags, pages=pages):
        logger.error("Progetto oltre i limiti della licenza ({}): comunicazione PLC disattivata",
                     "; ".join(status.limit_problems))
    return status


def install_license(config: ConfigFile, text: str, **kwargs: Any) -> License:
    """Verifica e salva la licenza in config/licenza.lic; LicenseError se non valida."""
    lic = parse_license(text, **kwargs)
    path = license_path(config)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(format_license_file(find_token(text), lic.raw), encoding="utf-8", newline="")
    os.replace(tmp, path)
    logger.info("Licenza {} installata ({})", lic.serial, lic.label)
    return lic


# ---- riga di comando: python -m scada_core.licensing ---------------------------------------------
def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="scada-licenza", description="Licenza di scada-lite su questo PC")
    parser.add_argument("-c", "--config", default="config/plant.yaml")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("codice", help="mostra il codice richiesta da inviare al fornitore")
    sub.add_parser("stato", help="mostra la licenza in uso")
    install = sub.add_parser("attiva", help="installa una licenza ricevuta (file .lic)")
    install.add_argument("file")
    args = parser.parse_args(argv)
    if args.command in (None, "codice"):
        print(request_code())
        return 0
    try:
        config = ConfigFile.load(args.config)
    except ConfigError as exc:
        print(f"Configurazione non valida: {exc}", file=sys.stderr)
        return 2
    if args.command == "attiva":
        try:
            lic = install_license(config, Path(args.file).read_text(encoding="utf-8", errors="ignore"))
        except (LicenseError, OSError) as exc:
            print(f"Licenza non installata: {exc}", file=sys.stderr)
            return 1
        print(f"Licenza {lic.serial} installata: {lic.label}. Riavviare lo SCADA.")
        return 0
    status = evaluate(config)
    print(status.summary())
    print(f"Codice richiesta di questo PC: {request_code()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
