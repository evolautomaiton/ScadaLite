"""Configurazione dell'accesso remoto: sezione `remote` di plant.yaml.

    remote:
      enabled: false              # spento finché non lo si accende esplicitamente
      host: 0.0.0.0               # indirizzo di ascolto (127.0.0.1 = solo da questo computer)
      port: 8443
      users_file: remote_users.yaml
      certificate: ""             # vuoti = certificato autofirmato generato in remote_tls/
      private_key: ""
      allow: [192.168.0.0/16, 10.0.0.0/8, 172.16.0.0/12]   # reti ammesse (vuoto = tutte)
      idle_minutes: 15            # uscita automatica per inattività
      max_session_hours: 12
      lockout: {attempts: 5, minutes: 15}
      audit_file: ../logs/remote_audit.log
      trusted_proxies: []         # proxy inverso davanti al servizio: IP da cui accettare X-Forwarded-For
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scada_core.config import ConfigFile
from scada_core.errors import ConfigError

DEFAULT_ALLOW = ("127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")


@dataclass
class RemoteConfig:
    enabled: bool = False
    host: str = "0.0.0.0"
    port: int = 8443
    users_file: Path = Path("remote_users.yaml")
    certificate: Path | None = None
    private_key: Path | None = None
    tls_dir: Path = Path("remote_tls")
    allow: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = field(default_factory=list)
    idle_minutes: float = 15.0
    max_session_hours: float = 12.0
    lockout_attempts: int = 5
    lockout_minutes: float = 15.0
    audit_file: Path | None = None
    trusted_proxies: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = field(default_factory=list)

    @classmethod
    def from_config(cls, config: ConfigFile) -> "RemoteConfig":
        data: dict[str, Any] = config.section("remote") if isinstance(config.data.get("remote"), dict) else {}
        try:
            port = int(data.get("port", 8443))
            if not 1 <= port <= 65535:
                raise ValueError(f"porta {port} non valida")
            lockout = data.get("lockout") or {}
            cert, key = data.get("certificate") or None, data.get("private_key") or None
            if bool(cert) != bool(key):
                raise ValueError("certificate e private_key vanno indicati insieme")
            allow = data.get("allow")
            return cls(
                enabled=bool(data.get("enabled", False)),
                host=str(data.get("host", "0.0.0.0")),
                port=port,
                users_file=config.resolve(data.get("users_file") or "remote_users.yaml"),  # type: ignore[arg-type]
                certificate=config.resolve(cert),
                private_key=config.resolve(key),
                tls_dir=config.resolve(data.get("tls_dir") or "remote_tls"),  # type: ignore[arg-type]
                allow=_networks(DEFAULT_ALLOW if allow is None else allow),
                idle_minutes=float(data.get("idle_minutes", 15)),
                max_session_hours=float(data.get("max_session_hours", 12)),
                lockout_attempts=int(lockout.get("attempts", 5)),
                lockout_minutes=float(lockout.get("minutes", 15)),
                audit_file=config.resolve(data.get("audit_file") or "../logs/remote_audit.log"),
                trusted_proxies=_networks(data.get("trusted_proxies") or []),
            )
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"remote: {exc}") from None

    def ip_allowed(self, ip: str) -> bool:
        if not self.allow:
            return True
        try:
            address = ipaddress.ip_address(ip)
        except ValueError:
            return False
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        return any(address in network for network in self.allow)

    def is_trusted_proxy(self, ip: str) -> bool:
        try:
            address = ipaddress.ip_address(ip)
        except ValueError:
            return False
        return any(address in network for network in self.trusted_proxies)


def _networks(items: Any) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    if isinstance(items, str):
        items = [items]
    return [ipaddress.ip_network(str(item).strip(), strict=False) for item in items or [] if str(item).strip()]
