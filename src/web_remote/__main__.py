"""Accesso remoto di scada-lite (HTTPS, utenti con password e TOTP).

    python -m web_remote -c config/plant.yaml                    avvia il servizio
    python -m web_remote --source mock                           con i tag simulati (prove, demo)
    python -m web_remote utenti aggiungi mario --ruolo operatore  nuovo utente (chiede la password)
    python -m web_remote utenti elenco
    python -m web_remote utenti password mario                   nuova password (chiude le sessioni)
    python -m web_remote utenti totp mario                       nuovo segreto TOTP (nuovo QR)
    python -m web_remote utenti ruolo mario visualizzatore
    python -m web_remote utenti disattiva mario | attiva mario | rimuovi mario
    python -m web_remote certificato                             impronta e scadenza del certificato
    python -m web_remote gestione                                finestra «Gestione remota»
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from loguru import logger

from scada_core.config import ConfigFile
from scada_core.errors import ConfigError

from .config import RemoteConfig
from .security import ROLE_LABELS, ROLES, UserStore, totp_uri
from .tls import expires, fingerprint, generate_self_signed


def print_totp(username: str, secret: str) -> None:
    """QR da inquadrare con l'app di autenticazione (o segreto da inserire a mano)."""
    uri = totp_uri(username, secret)
    print("\nInquadra il codice con l'app di autenticazione (Google/Microsoft Authenticator, FreeOTP…):\n")
    try:
        import segno

        segno.make(uri, error="m").terminal(compact=True)
    except ImportError:
        print("  (codice QR non disponibile: libreria segno non installata)")
    print(f"\nOppure inserisci a mano il segreto: {' '.join(secret[i:i + 4] for i in range(0, len(secret), 4))}")
    print("Tipo: basato sul tempo, 6 cifre, 30 secondi.\n")


def ask_password(username: str) -> str:
    if not sys.stdin.isatty():
        raise ValueError("la password si chiede solo da un terminale interattivo: "
                         "esegui il comando in una finestra del terminale")
    first = getpass.getpass(f"Password per {username} (almeno 12 caratteri): ")
    if getpass.getpass("Ripeti la password: ") != first:
        raise ValueError("le due password non coincidono")
    return first


def cert_paths(remote: RemoteConfig) -> tuple[Path, Path, bool]:
    """(certificato, chiave, autofirmato)."""
    if remote.certificate and remote.private_key:
        return remote.certificate, remote.private_key, False
    return remote.tls_dir / "certificato.pem", remote.tls_dir / "chiave.pem", True


def ensure_certificate(remote: RemoteConfig) -> tuple[Path, Path]:
    cert, key, self_signed = cert_paths(remote)
    if self_signed and not (cert.exists() and key.exists()):
        generate_self_signed(cert, key, [remote.host] if remote.host not in ("0.0.0.0", "::") else None)
        logger.warning("Generato un certificato autofirmato in {}", cert.parent)
    if not cert.exists() or not key.exists():
        raise ConfigError(f"certificato o chiave non trovati: {cert}, {key}")
    return cert, key


def users_command(remote: RemoteConfig, args: argparse.Namespace) -> int:
    store = UserStore(remote.users_file)
    action = args.azione
    if action == "elenco":
        users = store.all()
        if not users:
            print(f"Nessun utente in {remote.users_file}")
        for user in users:
            state = "" if user.enabled else "  (disattivato)"
            print(f"{user.name:24} {user.role:15} {ROLE_LABELS[user.role]}{state}")
        return 0
    if not args.nome:
        raise ValueError("indica il nome dell'utente")
    name = args.nome
    if action == "aggiungi":
        user = store.add(name, ask_password(name), args.ruolo)
        print(f"Utente {name} creato ({ROLE_LABELS[user.role]}).")
        print_totp(name, user.totp_secret)
    elif action == "password":
        store.set_password(name, ask_password(name))
        print(f"Password di {name} cambiata: le sessioni aperte si chiudono entro pochi secondi.")
    elif action == "totp":
        user = store.reset_totp(name)
        print(f"Nuovo segreto TOTP per {name}: il vecchio non vale più.")
        print_totp(name, user.totp_secret)
    elif action == "ruolo":
        if args.valore not in ROLES:
            raise ValueError(f"ruolo: {', '.join(ROLES)}")
        store.set_role(name, args.valore)
        print(f"{name}: {ROLE_LABELS[args.valore]}")
    elif action in ("disattiva", "attiva"):
        store.set_enabled(name, action == "attiva")
        print(f"{name} {'attivato' if action == 'attiva' else 'disattivato'}")
    elif action == "rimuovi":
        store.remove(name)
        print(f"Utente {name} rimosso")
    return 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m web_remote", description="Accesso remoto di scada-lite (HTTPS)")
    parser.add_argument("-c", "--config", default="config/plant.yaml")
    parser.add_argument("--source", help="un unico driver per tutti i tag, es. mock (default: connections.yaml)")
    common = argparse.ArgumentParser(add_help=False)   # -c vale anche dopo il comando
    common.add_argument("-c", "--config", default=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="comando")
    users = sub.add_parser("utenti", help="gestione degli utenti remoti", parents=[common])
    users.add_argument("azione", choices=("aggiungi", "elenco", "password", "totp", "ruolo", "disattiva", "attiva", "rimuovi"))
    users.add_argument("nome", nargs="?")
    users.add_argument("valore", nargs="?", help="per «ruolo»: visualizzatore o operatore")
    users.add_argument("--ruolo", choices=ROLES, default="visualizzatore")
    sub.add_parser("certificato", help="impronta e scadenza del certificato TLS (lo genera se manca)", parents=[common])
    sub.add_parser("gestione", help="finestra per utenti, avvio/arresto del servizio e registro", parents=[common])
    args = parser.parse_args(argv)

    if args.comando == "gestione":
        from .gui import main as gui_main   # PySide6 solo qui

        gui_main(["-c", args.config])
        return
    try:
        config = ConfigFile.load(args.config)
        remote = RemoteConfig.from_config(config)
        if args.comando == "utenti":
            sys.exit(users_command(remote, args))
        if args.comando == "certificato":
            cert, _key = ensure_certificate(remote)
            print(f"Certificato: {cert}\nImpronta SHA-256: {fingerprint(cert)}\nScade il: {expires(cert):%d/%m/%Y}")
            sys.exit(0)
    except (ConfigError, ValueError) as exc:
        print(f"Errore: {exc}", file=sys.stderr)
        sys.exit(2)

    from .server import run   # importato qui: la gestione utenti funziona anche senza aiohttp

    sys.exit(run(config, remote, args.source))


if __name__ == "__main__":
    main()
