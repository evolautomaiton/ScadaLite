"""Certificato TLS dell'accesso remoto: solo HTTPS (TLS 1.2 o superiore), mai HTTP in chiaro.

Se in configurazione non c'è un certificato, al primo avvio se ne genera uno autofirmato
(ECDSA P-256, valido 2 anni, con nome del computer e indirizzi IP locali); il browser lo segnala
la prima volta: si confronta l'impronta SHA-256 mostrata all'avvio e si accetta. In produzione è
meglio un certificato firmato dall'autorità aziendale o pubblica (chiavi `certificate`/`private_key`).
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import os
import socket
import ssl
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

VALID_DAYS = 730


def local_names() -> tuple[list[str], list[str]]:
    """Nomi DNS e indirizzi IP con cui il computer può essere raggiunto."""
    names = {"localhost", socket.gethostname()}
    try:
        names.add(socket.getfqdn())
    except OSError:
        pass
    ips = {"127.0.0.1", "::1"}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            ips.add(info[4][0].split("%")[0])
    except OSError:
        pass
    try:  # indirizzo della scheda verso la rete (senza inviare nulla)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("10.255.255.255", 1))
            ips.add(probe.getsockname()[0])
    except OSError:
        pass
    return sorted(n for n in names if n), sorted(ips)


def generate_self_signed(cert_path: Path, key_path: Path, extra_names: list[str] | None = None) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    dns, ips = local_names()
    dns = list(dict.fromkeys(dns + [n for n in extra_names or [] if not _is_ip(n)]))
    ips = list(dict.fromkeys(ips + [n for n in extra_names or [] if _is_ip(n)]))
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"scada-lite {socket.gethostname()}"[:64]),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "scada-lite")])
    now = dt.datetime.now(dt.timezone.utc)
    san = [x509.DNSName(n) for n in dns] + [x509.IPAddress(ipaddress.ip_address(i)) for i in ips]
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=VALID_DAYS))
        .add_extension(x509.SubjectAlternativeName(san), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def _is_ip(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
        return True
    except ValueError:
        return False


def fingerprint(cert_path: Path) -> str:
    cert = x509.load_pem_x509_certificate(Path(cert_path).read_bytes())
    digest = cert.fingerprint(hashes.SHA256()).hex().upper()
    return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))


def expires(cert_path: Path) -> dt.datetime:
    return x509.load_pem_x509_certificate(Path(cert_path).read_bytes()).not_valid_after_utc


def server_context(cert_path: Path, key_path: Path) -> ssl.SSLContext:
    """Contesto TLS lato server: solo TLS 1.2+, cifrari moderni del sistema."""
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(str(cert_path), str(key_path))
    return context
